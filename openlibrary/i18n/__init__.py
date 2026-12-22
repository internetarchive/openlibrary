import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime
from io import BytesIO
from pathlib import Path

import web
from babel.messages import Catalog, Message
from babel.messages.extract import (
    extract_from_dir,
    extract_from_file,
    extract_javascript,
    extract_python,
)
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po, write_po
from babel.support import Translations

from .validators import check_source_string, render_errors, validate

root = os.path.dirname(__file__)


def error_color_fn(text: str) -> str:
    """Styles the text for printing to console with error color."""
    return "\033[91m" + text + "\033[0m"


def success_color_fn(text: str) -> str:
    """Styles the text for printing to console with success color."""
    return "\033[92m" + text + "\033[0m"


def warning_color_fn(text: str) -> str:
    """Styles the text for printing to console with warning color."""
    return "\033[93m" + text + "\033[0m"


def get_untracked_files(dirs: list[str], extensions: tuple[str, ...] | str) -> set[Path]:
    """Returns a set of all currently untracked files with specified extension(s)."""
    untracked_files = {
        Path(line)
        for dir in dirs
        for line in subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", dir],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        ).stdout.split("\n")
        if line.endswith(extensions)
    }

    return untracked_files


def _compile_translation(po, mo):
    try:
        with open(po, "rb") as po_file:
            catalog = read_po(po_file)

        with open(mo, "wb") as mo_file:
            write_mo(mo_file, catalog)
        print("compiled", mo, file=web.debug)
    except Exception as e:
        print("failed to compile", po, file=web.debug)
        raise e


def _validate_catalog(
    catalog: Catalog,
) -> Iterator[tuple[Message, list[str], list[str]]]:
    for message in catalog:
        if message.lineno:
            warnings: list[str] = []
            errors: list[str] = validate(message, catalog)

            if message.fuzzy:
                warnings.append(f'"{message.string}" is fuzzy')

            if warnings or errors:
                yield message, warnings, errors


def validate_translations(args: list[str]):
    """Validates all locales passed in as arguments.

    If no arguments are passed, all locales will be validated.

    Returns a dictionary of locale-validation error count
    key-value pairs.
    """
    locales = args or get_locales()
    results = {}

    for locale in locales:
        po_path = os.path.join(root, locale, "messages.po")

        if os.path.exists(po_path):
            num_errors = 0
            error_print: list[str] = []
            with open(po_path, "rb") as po_file:
                catalog = read_po(po_file)
            for message, warnings, errors in _validate_catalog(catalog):
                for w in warnings:
                    print(warning_color_fn(f"openlibrary/i18n/{locale}/messages.po:{message.lineno}: ") + w)

                if errors:
                    num_errors += len(errors)
                    error_print.append(
                        error_color_fn(f"openlibrary/i18n/{locale}/messages.po:{message.lineno}: ") + repr(message.string),
                    )
                    error_print.extend(errors)

            if num_errors == 0:
                print(success_color_fn(f'Translations for locale "{locale}" are valid!'))
            else:
                for e in error_print:
                    print(e)
                print(error_color_fn("\nValidation failed..."))
                print(error_color_fn("Please correct the errors before proceeding."))
            results[locale] = num_errors
        else:
            print(f'Portable object file for locale "{locale}" does not exist.')

    return results


def get_locales():
    return [d for d in os.listdir(root) if (os.path.isdir(os.path.join(root, d)) and os.path.exists(os.path.join(root, d, "messages.po")))]


def extract_templetor(fileobj, keywords, comment_tags, options):
    """Extract i18n messages from web.py templates."""
    try:
        instring = fileobj.read().decode("utf-8")
        # Replace/remove inline js '\$' which interferes with the Babel python parser:
        cleaned_string = instring.replace(r"\$", "")
        code = web.template.Template.generate_code(cleaned_string, fileobj.name)
        f = BytesIO(code.encode("utf-8"))  # Babel wants bytes, not strings
    except Exception as e:
        print("Failed to extract " + fileobj.name + ":", repr(e), file=web.debug)
        return []
    return extract_python(f, keywords, comment_tags, options)


def extract_vue(fileobj, keywords, comment_tags, options):
    """Extract i18n messages from a Vue single-file component's ``<script>`` blocks.

    Babel's JavaScript extractor can't read the ``<template>``, so a ``.vue`` file calls
    ``_()`` in its script and the template shows the result. A call anywhere outside the
    scripts is an error, since it would never be translated.
    """
    source = fileobj.read().decode("utf-8")
    scripts = list(re.finditer(r"<script[^>]*>(.*?)</script[^>]*>", source, re.DOTALL | re.IGNORECASE))
    outside_scripts = re.sub(r"<script[^>]*>.*?</script[^>]*>", "", source, flags=re.DOTALL | re.IGNORECASE)
    if re.search(r"\b(?:_|n?gettext)\(", outside_scripts):
        raise ValueError(f"{getattr(fileobj, 'name', 'a .vue file')}: call _() in <script>, not <template>, or it won't be extracted")
    for script in scripts:
        offset = source[: script.start(1)].count("\n")
        for lineno, funcname, message, comments in extract_javascript(BytesIO(script[1].encode("utf-8")), keywords, comment_tags, options):
            yield lineno + offset, funcname, message, comments


# Babel wraps every line of messages.pot at 76 chars, including the ``#:`` location
# comments that list which templates use each string. When a string gains or loses one
# file, that wrapping re-flows the whole block and rewrites filenames that didn't change,
# turning unrelated edits into overlapping diffs and causing spurious merge conflicts.
# Writing with a very large width disables wrapping, so each location comment stays on a
# single line and adding a file just extends that line — unrelated changes no longer
# share, or conflict on, any lines. (``width=0`` does *not* work: Babel mirrors
# ``xgettext`` and always wraps comments at 76 regardless, while only unwrapping the
# message text — the opposite of what we want.)
POT_WIDTH = 1_000_000


# Where JavaScript's ``_()`` / ``ngettext()`` calls live, relative to the repository root.
JAVASCRIPT_SOURCES = ("openlibrary/components", "openlibrary/plugins/openlibrary/js")
JAVASCRIPT_METHODS = [("**.js", "javascript"), ("**.vue", "openlibrary.i18n:extract_vue")]
# Lit templates are tagged template literals; without this, calls inside them are missed.
JAVASCRIPT_OPTIONS = {"**.js": {"parse_template_string": True}, "**.vue": {"parse_template_string": True}}

# JavaScript sources with many strings that only one page shows, by page. ``make i18n`` leaves
# them out of the catalog every page loads and writes ``<lang>.<page>.js``, which that page loads itself.
PAGE_CATALOG_SOURCES = {
    "explore": (
        "openlibrary/components/LibraryExplorer/ddc.js",
        "openlibrary/components/LibraryExplorer/lcc.js",
    ),
}


def extract_messages(sources: list[str], verbose: bool, skip_untracked: bool):
    # The creation date is hard-coded to prevent merge conflicts from i18n auto-updates.
    # Occasional manual bumps are fine to make it more up-to-date
    fixed_creation_date = datetime.fromisoformat("2026-04-28 18:58-0400")
    catalog = Catalog(
        project="Open Library",
        copyright_holder="Internet Archive",
        creation_date=fixed_creation_date,
    )
    METHODS = [
        ("**.py", "python"),
        ("**.html", "openlibrary.i18n:extract_templetor"),
        ("**.jinja", "jinja2.ext:babel_extract"),
        *JAVASCRIPT_METHODS,
    ]
    OPTIONS = JAVASCRIPT_OPTIONS
    COMMENT_TAGS = ["NOTE:"]

    skipped_files = set()
    if skip_untracked:
        skipped_files = get_untracked_files(sources, (".py", ".html", ".jinja", ".js", ".vue"))

    for source in map(Path, sources):
        counts: dict[Path, int] = {}

        if source.is_file():
            glob, method = next((glb, method) for (glb, method) in METHODS if source.match(glb))
            extracted = extract_from_file(
                method,
                source,
                comment_tags=COMMENT_TAGS,
                options=OPTIONS.get(glob),
                strip_comment_tags=True,
            )

            # Make it have the same shape as extract_from_dir
            extracted = ((source, source, *x) for x in extracted)
        else:
            extracted = extract_from_dir(
                source,
                METHODS,
                OPTIONS,
                comment_tags=COMMENT_TAGS,
                strip_comment_tags=True,
            )

            # Make it have the same shape as extract_from_file
            extracted = ((source / x[0], x[0], *x[1:]) for x in extracted)

        for file_path, partial_path, lineno, message, comments, context in extracted:
            if file_path in skipped_files:
                continue
            counts[file_path] = counts.get(file_path, 0) + 1
            catalog.add(message, None, [(str(partial_path), lineno)], auto_comments=comments)

        if verbose:
            for file_path, count in counts.items():
                print(f"{count}\t{file_path}", file=sys.stderr)

    path = os.path.join(root, "messages.pot")
    with open(path, "wb") as f:
        write_po(f, catalog, include_lineno=False, width=POT_WIDTH)

    print("Updated strings written to", path)
    return check_source_strings(catalog)


def check_source_strings(catalog: Catalog) -> list[str]:
    """`path:line: problem` for every English msgid that translators can't translate well."""
    problems = []
    for message in catalog:
        if not message.id:
            continue
        msgids = message.id if message.pluralizable else (message.id,)
        found = [p for msgid in msgids for p in check_source_string(str(msgid))]
        # The English used as its own translation must pass the deploy check
        # (render_errors), or no translation of it can.
        english = Message(message.id, message.id, locations=message.locations, flags=message.flags)
        found += [
            f"Python's % fails on the English itself ({error.strip()}), so every translation fails at deploy."
            " For a literal %, leave it out of the string or pass a value and write %%,"
            ' e.g. _("%(percent)s%% done", percent=n); with no arguments users would see the %%'
            for error in render_errors(english)
        ]
        for problem in dict.fromkeys(found):
            for path, lineno in message.locations:
                problems.append(f"{path}:{lineno}: {problem}\n    {msgids[0]!r}")
    return problems


def compile_translations(locales: list[str], source: str | None = None):
    """Compile ``<source>/<locale>/messages.po`` for the server and the browser.

    ``source`` defaults to this directory, which is also where the ``.mo`` files are written.
    """
    locales_to_update = locales or get_locales()
    javascript_msgids = _javascript_msgids()

    for locale in locales_to_update:
        po_path = os.path.join(source or root, locale, "messages.po")
        mo_path = os.path.join(root, locale, "messages.mo")

        if os.path.exists(po_path):
            os.makedirs(os.path.dirname(mo_path), exist_ok=True)
            _compile_translation(po_path, mo_path)
            _write_javascript_catalog(locale, javascript_msgids[None])
            for page in PAGE_CATALOG_SOURCES:
                _write_page_javascript_catalog(locale, page, javascript_msgids[page])


def _javascript_catalog_path(name: str) -> Path:
    path = Path(root).parents[1] / "static" / "build" / "i18n" / f"{name}.js"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _write_javascript_catalog(locale: str, msgids: list[str | tuple[str, str]]) -> None:
    """Write ``static/build/i18n/<locale>.js``, which the page head loads for ``i18n.js``.

    It defines ``window.OL_I18N`` (the strings), ``window.OL_I18N_PLURALS`` (each plural's
    forms in the .po's order) and ``window.OL_I18N_PLURAL_RULE`` (the .po's own Plural-Forms
    rule, which picks a form's index), so the browser picks a plural's form exactly as the
    server does. Plurals stay out of ``OL_I18N``: an ``i18n.js`` and a catalog from different
    builds then show a plural in English rather than misreading it.
    """
    strings, plurals = javascript_catalog(locale, msgids)
    rule = plural_rule(load_translations(locale))
    # ASCII-only JSON, so the file reads the same whatever charset it's served with.
    _javascript_catalog_path(locale).write_text(
        f"window.OL_I18N = {json.dumps(strings, sort_keys=True)};\n"
        f"window.OL_I18N_PLURALS = {json.dumps(plurals, sort_keys=True)};\n"
        f"window.OL_I18N_PLURAL_RULE = function (n) {{ return Number({rule}); }};\n"
    )


def _write_page_javascript_catalog(locale: str, page: str, msgids: list[str | tuple[str, str]]) -> None:
    """Write ``static/build/i18n/<locale>.<page>.js``, which adds one page's strings to ``window.OL_I18N``.

    Plurals aren't written, so a page's sources must not call ``ngettext()``.
    """
    strings, _plurals = javascript_catalog(locale, msgids)
    _javascript_catalog_path(f"{locale}.{page}").write_text(f"window.OL_I18N = Object.assign(window.OL_I18N ?? {{}}, {json.dumps(strings, sort_keys=True)});\n")


def check_po_file(po_path: str) -> list[str]:
    """Reasons this .po file is unsafe to ship, or an empty list if it is safe.

    Unsafe means it would break ``make i18n`` (does not parse or compile), the
    compiled .mo would not load the way ``load_translations`` loads it (e.g. a
    malformed Plural-Forms header), or a translation that gets compiled would
    raise when rendered. Fuzzy entries are skipped because ``write_mo`` leaves
    them out of the .mo.
    """
    try:
        with open(po_path, "rb") as po_file:
            catalog = read_po(po_file, abort_invalid=True)
        mo = BytesIO()
        write_mo(mo, catalog)
        mo.seek(0)
        translations = Translations(mo)
        for n in range(1000):
            translations.plural(n)
    except Exception as e:
        return [f"does not parse/compile/load: {type(e).__name__}: {e}"]

    errors: list[str] = []
    for message in catalog:
        if message.id and not message.fuzzy:
            errors.extend(f"line {message.lineno}: {err}" for err in render_errors(message))
    return errors


def install_translations(source: str, dest: str = root) -> dict[str, list[str]]:
    """Copy ``<source>/<locale>/messages.po`` over ``<dest>/<locale>/messages.po``
    for every locale whose file passes ``check_po_file``.

    A locale that fails keeps whatever file ``dest`` already has. Returns each
    locale's problems; an empty list means it was installed.
    """
    locales = sorted(d for d in os.listdir(source) if os.path.isfile(os.path.join(source, d, "messages.po")))
    if not locales:
        raise ValueError(f"no locales with a messages.po found in {source}")

    results = {}
    for locale in locales:
        src_po = os.path.join(source, locale, "messages.po")
        results[locale] = check_po_file(src_po)
        if not results[locale]:
            os.makedirs(os.path.join(dest, locale), exist_ok=True)
            shutil.copyfile(src_po, os.path.join(dest, locale, "messages.po"))
    return results


def pull_translations() -> dict[str, list[str]]:
    """Compile openlibrary-i18n's translations, leaving the committed ``.po`` files alone.

    The ``I18N_REPO`` environment variable overrides the repository URL.
    Returns each locale's problems, as ``install_translations`` does.
    """
    repo = os.environ.get("I18N_REPO") or "https://github.com/internetarchive/openlibrary-i18n"
    with tempfile.TemporaryDirectory() as tmp:
        clone = os.path.join(tmp, "openlibrary-i18n")
        subprocess.run(["git", "clone", "-q", "--depth=1", "--branch=main", repo, clone], check=True)
        # Install over a copy, so a rejected locale still compiles from its committed file
        merged = shutil.copytree(root, os.path.join(tmp, "merged"))
        results = install_translations(os.path.join(clone, "locale"), merged)
        compile_translations(list(results), merged)
    return results


def update_translations(locales: list[str]):
    locales_to_update = locales or get_locales()
    print(f"Updating {locales_to_update}")

    pot_path = os.path.join(root, "messages.pot")
    with open(pot_path, "rb") as pot_file:
        template = read_po(pot_file)

    for locale in locales_to_update:
        po_path = os.path.join(root, locale, "messages.po")

        if os.path.exists(po_path):
            with open(po_path, "rb") as po_file:
                catalog = read_po(po_file)
            catalog.update(template)
            with open(po_path, "wb") as f:
                write_po(f, catalog)
            print("updated", po_path)
        else:
            print(f"ERROR: {po_path} does not exist...")

    compile_translations(locales_to_update)


def check_status(locales: list[str]):
    locales_to_update = locales or get_locales()
    pot_path = os.path.join(root, "messages.pot")

    with open(pot_path, "rb") as f:
        message_ids = {message.id for message in read_po(f)}

    for locale in locales_to_update:
        po_path = os.path.join(root, locale, "messages.po")

        if os.path.exists(po_path):
            with open(po_path, "rb") as f:
                catalog = read_po(f)
                ids_with_translations = {message.id for message in catalog if "".join(message.string or "").strip()}

            ids_completed = message_ids.intersection(ids_with_translations)
            validation_errors = _validate_catalog(catalog)
            total_warnings = 0
            total_errors = 0
            for message, warnings, errors in validation_errors:
                total_warnings += len(warnings)
                total_errors += len(errors)

            percent_complete = len(ids_completed) / len(message_ids) * 100
            all_green = percent_complete == 100 and total_warnings == 0 and total_errors == 0
            total_color = success_color_fn if all_green else lambda x: x
            warnings_color = warning_color_fn if total_warnings > 0 else success_color_fn
            errors_color = error_color_fn if total_errors > 0 else success_color_fn
            percent_color = success_color_fn if percent_complete == 100 else warning_color_fn if percent_complete > 25 else error_color_fn
            print(
                total_color(
                    "\t".join(
                        [
                            locale,
                            percent_color(f"{percent_complete:6.2f}% complete"),
                            warnings_color(f"{total_warnings:2d} warnings"),
                            errors_color(f"{total_errors:2d} errors"),
                            f"openlibrary/i18n/{locale}/messages.po",
                        ]
                    )
                )
            )

            if len(locales) == 1:
                print(f"---- validate {locale} ----")
                validate_translations(locales)
        else:
            print(f"ERROR: {po_path} does not exist...")


def generate_po(args):
    if args:
        po_dir = os.path.join(root, args[0])
        pot_src = os.path.join(root, "messages.pot")
        po_dest = os.path.join(po_dir, "messages.po")

        if os.path.exists(po_dir):
            if os.path.exists(po_dest):
                print(f"Portable object file already exists at {po_dest}")
            else:
                shutil.copy(pot_src, po_dest)
                os.chmod(po_dest, 0o666)
                print(f"File created at {po_dest}")
        else:
            os.mkdir(po_dir)
            os.chmod(po_dir, 0o777)
            shutil.copy(pot_src, po_dest)
            os.chmod(po_dest, 0o666)
            print(f"File created at {po_dest}")
    else:
        print("Add failed. Missing required locale code.")


@functools.lru_cache(maxsize=256)
def load_translations(lang: str):
    """Cache translations without retaining unlimited request-provided locales."""
    mo_path = os.path.join(root, lang, "messages.mo")

    if os.path.exists(mo_path):
        return Translations(open(mo_path, "rb"))


# A C plural expression is also valid JavaScript; nothing outside these characters belongs in one.
_PLURAL_RULE = re.compile(r"[n0-9\s()?:<>=!&|%]+")


def plural_rule(translations: Translations | None) -> str:
    """The ``plural=`` expression from these translations' Plural-Forms header, as the server
    evaluates it: gettext's ``n != 1`` when there is no header."""
    header = translations.info().get("plural-forms", "") if translations else ""
    match = re.search(r"plural=([^;]*)", header)
    rule = match.group(1).strip() if match else "n != 1"
    if not _PLURAL_RULE.fullmatch(rule):
        raise ValueError(f"Unexpected characters in plural rule: {rule!r}")
    return rule


def _javascript_msgids() -> dict[str | None, list[str | tuple[str, str]]]:
    """The strings JavaScript translates: the ``_()`` / ``ngettext()`` calls in ``JAVASCRIPT_SOURCES``.

    Keyed by the page whose catalog they go in (see ``PAGE_CATALOG_SOURCES``), ``None`` being
    the catalog every page loads.

    Read from the sources rather than messages.pot, whose copy can lag them (testing's
    integration branch keeps one PR's .pot when two PRs change it).
    """
    repo = Path(root).parents[1]
    page_of = {path: page for page, paths in PAGE_CATALOG_SOURCES.items() for path in paths}
    msgids: dict[str | None, dict[str | tuple[str, str], None]] = {page: {} for page in (None, *PAGE_CATALOG_SOURCES)}
    for source in JAVASCRIPT_SOURCES:
        for filename, _lineno, message, _comments, _context in extract_from_dir(repo / source, JAVASCRIPT_METHODS, JAVASCRIPT_OPTIONS):
            msgids[page_of.get(f"{source}/{filename}")][message] = None
    return {page: list(found) for page, found in msgids.items()}


def javascript_catalog(lang: str, msgids: list[str | tuple[str, str]]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """This language's translations of ``msgids`` (from ``_javascript_msgids()``), for ``i18n.js``.

    Two maps: each string to its translation, and each plural's singular to its forms in the
    .po's order, which ``window.OL_I18N_PLURAL_RULE`` indexes. Untranslated strings are left
    out, so the browser shows the English it already has.
    """
    strings: dict[str, str] = {}
    plurals: dict[str, list[str]] = {}
    if not (translations := load_translations(lang)):
        return strings, plurals
    for msgid in msgids:
        if isinstance(msgid, tuple):
            singular, plural = msgid
            forms = _plural_forms(translations, singular)
            if any(form not in (singular, plural) for form in forms):
                plurals[singular] = forms
        elif (text := translations.ugettext(msgid)) != msgid:
            strings[msgid] = text
    return strings, plurals


def _plural_forms(translations: Translations, singular: str) -> list[str]:
    """Every form of a plural's translation, in the .po's order; empty when it has none."""
    forms: list[str] = []
    while (form := translations._catalog.get((singular, len(forms)))) is not None:
        forms.append(form)
    return forms


def _request_lang():
    # Imported here, not at the top, so extracting strings (the generate-pot pre-commit hook) doesn't need the web app's dependencies.
    from openlibrary.utils.request_context import req_context

    return req_context.get().lang


class GetText:
    def __call__(self, string, *args, **kwargs):
        """Translate a given string to the language of the current locale."""
        # Get the website locale from the global ctx.lang variable, set in i18n_loadhook
        try:
            lang = _request_lang()
        except LookupError:
            lang = None

        if not lang:
            print(
                "Warning: No language set in request context. Returning untranslated string.",
                file=web.debug,
            )
            lang = "en"

        translations = load_translations(lang)
        value = (translations and translations.ugettext(string)) or string

        if args:
            value = value % args
        elif kwargs:
            value = value % kwargs

        return value

    def __getattr__(self, key):
        from infogami.utils.i18n import strings

        # for backward-compatability
        return strings.get("", key)


class LazyGetText:
    def __call__(self, string, *args, **kwargs):
        """Translate a given string lazily."""
        return LazyObject(lambda: GetText()(string, *args, **kwargs))


class LazyObject:
    def __init__(self, creator):
        self._creator = creator

    def __str__(self):
        return web.safestr(self._creator())

    def __repr__(self):
        return repr(self._creator())

    def __add__(self, other):
        return self._creator() + other

    def __radd__(self, other):
        return other + self._creator()


def ungettext(s1, s2, _n, *a, **kw):
    # Get the website locale from the global ctx.lang variable, set in i18n_loadhook
    translations = load_translations(_request_lang())
    value = translations and translations.ungettext(s1, s2, _n)
    if not value:
        # fallback when translation is not provided
        if _n == 1:
            value = s1
        else:
            value = s2

    if a:
        return value % a
    elif kw:
        return value % kw
    else:
        return value


gettext = GetText()
ugettext = gettext
lgettext = LazyGetText()
_ = gettext
