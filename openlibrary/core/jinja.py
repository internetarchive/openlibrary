import textwrap
from functools import cache as functools_cache
from pathlib import Path
from typing import Any

import web
from jinja2 import Environment, FileSystemLoader, StrictUndefined, Template
from markupsafe import Markup
from markupsafe import escape as _markupsafe_escape

from openlibrary.utils import server_timing


class _TimedTemplate(Template):
    """Times every render for the Server-Timing header, however it's called."""

    def render(self, *args: Any, **kwargs: Any) -> str:
        with server_timing.timed_render("render-jinja"):
            return super().render(*args, **kwargs)


def render_jinja_template(template_name: str, **kwargs: Any) -> str:
    """Render a Jinja template and return the resulting HTML string.

    A generic helper to render any Jinja template from the macros or
    templates directory and pass it values, from Templetor templates,
    other Jinja templates, or plain Python.

    Usage in Templetor template:
        $:render_template("MyTemplate.html.jinja", foo="bar")

    Usage in Python (e.g. serving the site layout):
        render_jinja_template("shell/base.html.jinja", page=page)
    """
    env = get_jinja_env()
    template = env.get_template(template_name)
    return template.render(**kwargs)


def render_jinja_macro(template_name: str, macro_name: str, /, **kwargs: Any) -> Markup:
    """Call one macro from a Jinja macro file and return its HTML.

    For Templetor and Python callers of a reusable piece; a Jinja template imports
    the macro instead. Usage in a Templetor template:
        $:render_jinja_macro("ReturnForm.html.jinja", "return_form", action_url=url, expiry=None, redirect_to=request.fullpath)
    """
    macro = getattr(get_jinja_env().get_template(template_name).module, macro_name)
    with server_timing.timed_render("render-jinja"):
        return Markup(macro(**kwargs))


def register_jinja_helpers(env: Environment) -> None:
    """Register the shared Jinja filters, and the `render_once` global, on `env`.

    Formatters (`commify`, `format_decimal`, `datestr`, `datetimestr_utc`, `commify_list`,
    `extract_year`) are filters, so templates write `{{ n | commify }}` and callers don't
    pass helper functions down through every include. `render_once` lets the template
    that draws a page-wide dialog claim it on first use.
    """
    from openlibrary.core.helpers import commify, datestr, datetimestr_utc, extract_year, format_decimal
    from openlibrary.plugins.upstream.utils import commify_list, render_once

    env.globals["render_once"] = render_once

    env.filters["commify"] = commify
    env.filters["format_decimal"] = format_decimal
    env.filters["datestr"] = datestr
    env.filters["datetimestr_utc"] = datetimestr_utc
    # Items may be Markup (links); plain strings are escaped, so the list is safe HTML.
    env.filters["commify_list"] = lambda items: Markup(commify_list([_markupsafe_escape(x) for x in items]))
    env.filters["extract_year"] = extract_year

    # A force-escape filter that works even under autoescape=True.
    # Jinja2's built-in ``escape``/``e`` filter is a no-op when autoescaping
    # is already active because the template output is wrapped in ``Markup``
    # and markupsafe treats ``Markup`` → ``escape`` as identity.  This filter
    # converts its input to a plain ``str`` first, so virtual escaping still
    # happens.
    env.filters["force_escape"] = lambda s: _markupsafe_escape(str(s).strip())
    env.filters["dedent"] = lambda s: textwrap.dedent(str(s)).strip()


@functools_cache
def get_jinja_env() -> Environment:
    """Lazily initialize and return the Jinja2 environment (cached after first call).

    Per Jinja docs, a single Environment instance should be reused to take
    advantage of template compilation caching.
    """

    def _jinja_gettext(message: str) -> str:
        """Gettext callable for Jinja's ``install_gettext_callables``.

        Translates ``message`` using the current request's locale, then returns
        the translated string.  Jinja handles ``%(name)s``-style formatting
        separately when ``newstyle=True``, so this function only does the
        lookup — no ``%`` formatting.

        Imports are kept inside the closure so that monkeypatching in tests
        picks up the patched ``load_translations`` at render time.
        """
        from openlibrary.i18n import load_translations
        from openlibrary.utils.request_context import req_context

        translations = load_translations(req_context.get().lang)
        return translations.ugettext(message) if translations else message

    def _jinja_ngettext(singular: str, plural: str, n: int) -> str:
        """Ngettext callable for Jinja's ``install_gettext_callables``."""
        from openlibrary.i18n import load_translations
        from openlibrary.utils.request_context import req_context

        if translations := load_translations(req_context.get().lang):
            return translations.ungettext(singular, plural, n)
        return singular if n == 1 else plural

    env = Environment(
        loader=FileSystemLoader(
            [
                Path(__file__).resolve().parents[1] / "macros",
                Path(__file__).resolve().parents[1] / "templates",
            ]
        ),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        extensions=["jinja2.ext.i18n"],
    )
    env.template_class = _TimedTemplate
    env.install_gettext_callables(
        _jinja_gettext,
        _jinja_ngettext,
        newstyle=True,
    )
    env.policies["ext.i18n.trimmed"] = True

    # Expose Templetor's render_template to Jinja templates so they can
    # include Templetor subtemplates.
    # Import is deferred to avoid circular imports at module level.
    from infogami.utils.view import render_template

    def _render_templetor_template(name: str, *args: Any, **kwargs: Any) -> Markup:
        """Render a Templetor template and return it as trusted HTML.

        ``Markup`` because a rendered template is HTML by construction and
        the env autoescapes — without it every call site would need
        ``|safe`` (see ``icon`` below for the same rationale).
        """
        return Markup(str(render_template(name, *args, **kwargs)))

    env.globals["render_templetor_template"] = _render_templetor_template

    def _icon(name: str, size: str = "md", label: str = "", extra_class: str = "", slot: str = "") -> Markup:
        """Draw an icon from the icon sprite. See /developers/design/icons.

        Jinja has no ``macros`` namespace, so without this global every template
        wanting an icon must be handed the macro as a render kwarg. ``Markup``
        because the macro emits trusted SVG and the env autoescapes.
        """
        macro = web.template.Template.globals["macros"]["icon"]
        rendered = macro(name, size=size, label=label, extra_class=extra_class, slot=slot)
        return Markup(str(rendered).strip())

    # An exception to the "10 or more templates" rule below: an icon is a design
    # system primitive any template may need.
    env.globals["icon"] = _icon

    # static_url is used by many templates (site shell, nav, macros) so it
    # is a true Jinja global, like icon. Import here to avoid circular
    # import at module load time.
    from openlibrary.plugins.upstream.code import static_url

    env.globals["static_url"] = static_url
    register_jinja_helpers(env)

    # Note on ``env.globals``:
    # Only register a callable here when it is used by roughly 10 or more
    # templates. For one-off helpers, pass the function as a keyword argument
    # to ``template.render(...)`` at the call site instead. This keeps the
    # shared env's surface area small and makes template dependencies
    # explicit and easy to grep for at the render call. Pure value formatters
    # go in ``env.filters`` via ``register_jinja_helpers`` instead. The exceptions
    # are ``icon``, ``static_url``, ``render_templetor_template`` and ``render_once``.
    # ``render_once`` is one because a page-wide dialog must be claimed by the
    # template that draws it, or a caller can claim it and draw nothing.
    #
    # ``install_gettext_callables`` auto-registers ``_``, ``gettext``, and
    # ``ngettext`` in ``env.globals`` — no manual globals registration needed.
    return env
