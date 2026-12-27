from markupsafe import Markup, escape
from pymarc.record import Record

# Record content comes from archive.org files anyone can upload, so every piece is escaped.
LINE_BREAK = Markup("<br>")
ESC_CHAR = Markup("<b>[esc]</b>")


def esc(s: str) -> Markup:
    return escape(s).replace("\n", LINE_BREAK).replace("\x1b", ESC_CHAR)


def subfields(line) -> Markup:
    if isinstance(line, str):
        return esc(line)
    return Markup("{}{} ").format(line["ind1"], line["ind2"]) + Markup("").join(
        Markup("<b>${}</b>{}").format(k, esc(v)) for s in line["subfields"] for k, v in s.items()
    )


class html_record:
    def __init__(self, data):
        assert len(data) == int(data[:5])
        self.data = data
        self.record = Record(data)
        self.leader = self.record.leader

    def html(self) -> Markup:
        return Markup("<br>\n").join(
            Markup("<b>{}</b> <code>{}</code>").format(tag, subfields(value)) for r in self.record.as_dict()["fields"] for tag, value in r.items()
        )
