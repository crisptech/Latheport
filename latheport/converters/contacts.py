"""Contacts (vCard .vcf) and calendars (iCalendar .ics) to tables (CSV, JSON) and back.

Both are "content lines": NAME;PARAM=value:value, long lines folded onto the next line with a
leading space, and , ; \\ and newlines escaped. One record per contact or event; columns use plain
names ("Mobile", "Start") and the common Google/Outlook export headers are understood on the way back.
"""

import datetime as dt
import quopri
import re
import uuid
from email.utils import quote, unquote
from pathlib import Path

from ..errors import ConversionError
from ..registry import converter, note
from ..textfile import read_text

# ---- content lines


def _unfold(text: str) -> list[str]:
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for raw in text.split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif lines and lines[-1].endswith("=") and "QUOTED-PRINTABLE" in lines[-1].split(":", 1)[0].upper():
            lines[-1] = lines[-1][:-1] + raw  # vCard 2.1 soft line break
        elif raw.strip():
            lines.append(raw)
    return lines


def _split(value: str, sep: str) -> list[str]:
    """Split on sep, but not on an escaped one."""
    return [p.replace("\\" + sep, sep) for p in re.split(rf"(?<!\\){re.escape(sep)}", value)]


def _unescape(v: str) -> str:
    return re.sub(r"\\([nN,;\\:])", lambda m: "\n" if m[1] in "nN" else m[1], v)


def _escape(v: str) -> str:
    return (str(v).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\n").replace("\n", "\\n"))


def _parse_line(line: str) -> tuple[str, dict[str, str], str]:
    """'item1.TEL;TYPE=CELL,VOICE:+1 555' -> ('TEL', {'TYPE': 'CELL,VOICE'}, '+1 555')."""
    m = re.match(r'((?:[^:"]|"[^"]*")*):(.*)', line)
    if not m:
        return "", {}, ""
    head, value = m[1], m[2]
    name, *params = re.findall(r'(?:[^;"]|"[^"]*")+', head) or [""]
    name = name.rsplit(".", 1)[-1].upper()
    found: dict[str, str] = {}
    for p in params:
        k, eq, v = p.partition("=")
        if eq:
            found[k.upper()] = (found.get(k.upper(), "") + "," + v.strip('"')).lstrip(",")
        else:  # vCard 2.1: bare "CELL" means TYPE=CELL, bare "QUOTED-PRINTABLE" an encoding
            key = "ENCODING" if k.upper() in ("QUOTED-PRINTABLE", "BASE64", "B") else "TYPE"
            found[key] = (found.get(key, "") + "," + k).lstrip(",")
    if found.get("ENCODING", "").upper() == "QUOTED-PRINTABLE":
        value = quopri.decodestring(value.encode("latin-1", "replace")).decode(found.get("CHARSET", "utf-8"), "replace")
        value = value.replace("\r\n", "\\n").replace("\n", "\\n")  # line breaks escaped, as in vCard 3 and 4
    return name, found, value


def _fold(line: str) -> str:
    """Lines longer than 75 bytes continue on the next line after a space (RFC 5545 / 6350)."""
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode()) > 75:
            out.append(cur)
            cur = " "
        cur += ch
    out.append(cur)
    return "\r\n".join(out)


def _components(text: str, kind: str) -> list[tuple[list[tuple[str, dict, str]], list[dict]]]:
    """Every BEGIN:kind ... END:kind block: its lines parsed, and each VALARM in it as name -> (params, value)
    (other nested blocks skipped)."""
    found, cur, depth = [], None, 0
    for line in _unfold(text):
        name, params, value = _parse_line(line)
        if name == "BEGIN":
            if value.upper() == kind and cur is None:
                cur, alarms, depth = [], [], 0
            elif cur is not None:
                depth += 1
                if depth == 1:
                    nested = {}
                    if value.upper() == "VALARM":
                        alarms.append(nested)
        elif name == "END":
            if cur is not None and depth == 0 and value.upper() == kind:
                found.append((cur, alarms))
                cur = None
            elif cur is not None:
                depth -= 1
        elif cur is not None and depth == 0:
            cur.append((name, params, value))
        elif cur is not None and depth == 1:
            nested[name] = (params, value)
    return found


# ---- tables in and out

def _records_in(src: Path, fmt: str) -> list[dict]:
    from .data import _records, load
    return [{k: v for k, v in r.items() if v not in (None, "")} for r in _records(load(src, fmt))]


def _records_out(records: list[dict], dst: Path, fmt: str) -> None:
    from .data import dump
    dump(records, dst, fmt)


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(header).lower()).strip()


# ---- vCard

_TEL = {"cell": "Mobile", "mobile": "Mobile", "iphone": "Mobile", "work": "Work phone", "home": "Home phone",
        "fax": "Fax"}
_ADR = {"work": "Work address", "home": "Home address"}
_EMAIL = {"work": "Work email", "home": "Home email"}
# properties that carry no contact data: the version and serialization bookkeeping a writer adds
_VCARD_META = frozenset({"VERSION", "PRODID", "REV", "UID", "KIND", "XML"})


def _types(params: dict) -> list[str]:
    return [t.strip().lower() for t in params.get("TYPE", "").split(",") if t.strip()]


def _add(rec: dict, key: str, value: str) -> None:
    if not value:
        return
    n, k = 1, key
    while k in rec:
        n += 1
        k = f"{key} {n}"
    rec[k] = value


def read_vcards(text: str) -> list[dict]:
    cards = []
    left_out: dict[str, int] = {}
    for lines, _ in _components(text, "VCARD"):
        rec: dict = {}
        for name, params, value in lines:
            if params.get("ENCODING", "").upper() in ("B", "BASE64"):
                left_out[name] = left_out.get(name, 0) + 1
                continue  # photos and keys
            if name == "FN":
                rec["Name"] = _unescape(value)
            elif name == "N":
                parts = [_unescape(p) for p in _split(value, ";")] + [""] * 5
                for key, v in zip(("Last name", "First name", "Middle name", "Prefix", "Suffix"), parts):
                    if v:
                        rec[key] = v
            elif name in ("NICKNAME", "TITLE", "ROLE", "BDAY", "ANNIVERSARY", "NOTE", "CATEGORIES"):
                key = {"NICKNAME": "Nickname", "TITLE": "Title", "ROLE": "Role", "BDAY": "Birthday",
                       "ANNIVERSARY": "Anniversary", "NOTE": "Note", "CATEGORIES": "Categories"}[name]
                _add(rec, key, _unescape(value))
            elif name == "ORG":
                parts = [_unescape(p) for p in _split(value, ";")]
                _add(rec, "Organization", parts[0])
                if len(parts) > 1:
                    _add(rec, "Department", parts[1])
            elif name == "EMAIL":
                label = next((_EMAIL[t] for t in _types(params) if t in _EMAIL), "Email")
                _add(rec, label, _unescape(value))
            elif name == "TEL":
                kinds = _types(params)
                # fax wins over the place: Outlook writes TEL;WORK;FAX, and the order of the types must not matter
                label = "Fax" if "fax" in kinds else next((_TEL[t] for t in kinds if t in _TEL), "Phone")
                _add(rec, label, _unescape(value).removeprefix("tel:"))
            elif name == "ADR":
                parts = [_unescape(p) for p in _split(value, ";")]
                label = next((_ADR[t] for t in _types(params) if t in _ADR), "Address")
                _add(rec, label, ", ".join(p.strip().replace("\n", ", ") for p in parts if p.strip()))
            elif name == "URL":
                _add(rec, "Website", _unescape(value))
            elif name and name not in _VCARD_META:
                left_out[name] = left_out.get(name, 0) + 1
        if "Name" not in rec:
            full = " ".join(rec.get(k, "") for k in ("First name", "Last name")).strip()
            if full or rec.get("Organization"):
                rec = {"Name": full or rec["Organization"], **rec}
        if rec:
            cards.append(rec)
    if left_out:
        total = sum(left_out.values())
        counts = ", ".join(f"{name} ({left_out[name]})" for name in sorted(left_out))
        note(f"{total} vCard {'property was' if total == 1 else 'properties were'} left out: {counts}")
    return cards


# header (normalized) -> our column; numbered Google/Outlook columns are matched by prefix below
_CONTACT_HEADERS = {
    "name": "Name", "full name": "Name", "display name": "Name", "first name": "First name",
    "given name": "First name", "last name": "Last name", "family name": "Last name", "surname": "Last name",
    "middle name": "Middle name", "additional name": "Middle name", "prefix": "Prefix", "name prefix": "Prefix",
    "suffix": "Suffix", "name suffix": "Suffix", "nickname": "Nickname", "organization": "Organization",
    "organisation": "Organization", "company": "Organization", "organization 1 name": "Organization",
    "department": "Department", "organization 1 department": "Department", "title": "Title",
    "job title": "Title", "organization 1 title": "Title", "email": "Email", "e mail": "Email",
    "email address": "Email", "e mail address": "Email", "mobile": "Mobile", "mobile phone": "Mobile",
    "cell": "Mobile", "cell phone": "Mobile", "phone": "Phone", "telephone": "Phone", "primary phone": "Phone",
    "work phone": "Work phone", "business phone": "Work phone", "home phone": "Home phone", "fax": "Fax",
    "business fax": "Fax", "address": "Address", "home address": "Home address", "work address": "Work address",
    "business address": "Work address", "birthday": "Birthday", "anniversary": "Anniversary", "role": "Role",
    "job role": "Role", "work email": "Work email", "business email": "Work email", "home email": "Home email",
    "website": "Website", "web page": "Website", "url": "Website", "note": "Note", "notes": "Note",
    "categories": "Categories", "group membership": "Categories",
    # the newer Google export names the organization's parts and its groups this way
    "organization name": "Organization", "organization title": "Title", "organization department": "Department",
}

# Google and Outlook spread a phone's kind and an address's parts over several columns; a row is read as a
# whole so that those columns become the TEL type and the ADR parts instead of a note.
_PHONE_KINDS = {"cell": "Mobile", "mobile": "Mobile", "iphone": "Mobile", "work": "Work phone",
                "home": "Home phone", "fax": "Fax"}
_COMMA = "\x00"  # a comma inside a label, kept apart from those between labels until it is written
# an address's parts in vCard 3.0's order (RFC 2426, 3.2.1)
_ADDRESS_SLOTS = ("pobox", "extended", "street", "locality", "region", "postal", "country")
_ADDRESS_HEADERS = {"po box": "pobox", "p o box": "pobox", "extended address": "extended", "street": "street",
                    "street 2": "street", "street 3": "street",
                    "city": "locality", "locality": "locality", "region": "region", "state": "region",
                    "postal code": "postal", "zip code": "postal", "country": "country",
                    "country region": "country"}
# Outlook's place prefix: Business Street, Home City, Other Postal Code
_ADDRESS_PLACES = {"business": "WORK", "home": "HOME", "other": ""}


def _address_column(header: str) -> tuple[str, str, str] | None:
    """(the group it belongs to, which part of ADR it is, its type) for a Google or Outlook address
    column: 'Address 1 - City' -> ('address 1', 'locality', ''), 'Business Street' -> ('business',
    'street', 'WORK'). None when the column is not part of an address."""
    h = _norm(header)
    place, _, tail = h.partition(" ")
    tail = tail.replace("address po box", "po box")  # Outlook's "Business Address PO Box"
    if place in _ADDRESS_PLACES and tail in _ADDRESS_HEADERS:
        return place, _ADDRESS_HEADERS[tail], _ADDRESS_PLACES[place]
    m = re.fullmatch(r"address (\d+) ([a-z ]+)", h)
    if not m:
        return None
    part = {"type": "type", "label": "type", "formatted": "formatted"}.get(m[2], _ADDRESS_HEADERS.get(m[2]))
    return (f"address {m[1]}", part, "") if part else None


def _type_column(header: str) -> tuple[str, int] | None:
    """('phone' | 'email', the number) for a Google column that names a value's kind: 'Phone 1 - Type'."""
    found = re.fullmatch(r"(e mail|email|phone) (\d+) (?:type|label)", _norm(header))
    if found:
        return ("email" if found[1] != "phone" else "phone"), int(found[2])
    plain = re.fullmatch(r"(e mail|email) (?:type|label)", _norm(header))  # Outlook's unnumbered pair
    return ("email", 1) if plain else None


def _contact_column(header: str) -> str | None:
    h = _norm(header)
    h = re.sub(r"^(e mail|email) (\d+) (address|value)$", r"email \2", h)  # "E-mail 2 Address"
    m = re.match(r"^(email|phone) (\d+)(?: value)?$", h)  # Google: "E-mail 1 - Value", "Phone 2 - Value"
    if m:
        return {"email": "Email", "phone": "Phone"}[m[1]] + ("" if m[2] == "1" else f" {m[2]}")
    base = re.sub(r" (\d+)$", "", h)
    if base in _CONTACT_HEADERS:
        n = h[len(base):].strip()
        return _CONTACT_HEADERS[base] + (f" {n}" if n and n != "1" else "")
    return None


def _kind(text: str) -> str:
    """A kind as Google writes it ('Work', or '* Work' for its own ones), to look up."""
    return text.strip().removeprefix("*").strip().lower()


def _free(card: dict, column: str) -> str:
    """The column itself, or the next numbered one when the contact already has a value there."""
    base, n, name = re.sub(r" \d+$", "", column), 1, column
    while name in card:
        n += 1
        name = f"{base} {n}"
    return name


def _contact_row(rec: dict) -> tuple[dict[str, str], list[tuple[str, list[str]]]]:
    """One table row as our columns, and its addresses as ADR parts.

    The row is read as a whole: Google's 'Phone 1 - Type' names the kind of 'Phone 1 - Value', its
    'Address 1 - Street', '- City' and so on are the parts of one address, and Labels are categories.
    Nothing of that reaches the note."""
    card: dict[str, str] = {}
    extra: list[str] = []
    addresses: dict[str, dict] = {}
    kinds: dict[tuple[str, int], str] = {}  # ('phone' or 'email', its number) -> Mobile, Work...
    categories: list[str] = []
    # first the columns that only say how another column is to be read
    for key, value in rec.items():
        header, text = str(key), str(value)
        address = _address_column(header)
        if address:
            group, part, place = address
            found = addresses.setdefault(group, {"parts": {}, "type": place, "formatted": ""})
            if part == "type":  # Google's 'Address 1 - Type': Work or Home, in any case
                found["type"] = {"work": "WORK", "home": "HOME"}.get(_kind(text), "")
            elif part == "formatted":
                found["formatted"] = text.strip()
            elif text.strip():
                # a street written over several columns keeps its own lines
                found["parts"][part] = "\n".join(filter(None, [found["parts"].get(part), text.strip()]))
            continue
        named = _type_column(header)
        if named:
            kinds[named] = _kind(text)
    # then the values themselves
    for key, value in rec.items():
        header, text = str(key), str(value)
        if _address_column(header) or _type_column(header):
            continue
        if _norm(header) in ("labels", "group membership"):  # 'Work ::: Friends ::: * myContacts'
            labels = [part.strip() for part in text.split(":::")]
            # a star marks Google's own groups: * myContacts is every contact, the others read well without it
            labels = [x.removeprefix("*").strip() for x in labels if _norm(x) != "mycontacts"]
            categories += [x.replace(",", _COMMA) for x in labels if x]
            continue
        column = _contact_column(header)
        if column is None:
            if text.strip():
                extra.append(f"{header}: {value}")
            continue
        if column.startswith("Phone") and kinds:  # 'Phone 1' with TYPE Mobile is our Mobile column
            number = int(column.split(" ")[1]) if " " in column else 1
            kind = kinds.get(("phone", number), "")
            kind = "Fax" if kind.endswith(" fax") else _PHONE_KINDS.get(kind)  # Work Fax, Home Fax
            if kind:
                column = kind + ("" if number == 1 else f" {number}")
        elif column.startswith("Email") and kinds:
            number = int(column.split(" ")[1]) if " " in column else 1
            kind = _EMAIL.get(kinds.get(("email", number), ""))
            if kind:
                column = kind + ("" if number == 1 else f" {number}")
        if re.match(r"(Phone|Mobile|Work phone|Home phone|Fax|Email|Work email|Home email)\b", column):
            if not text.strip():
                continue
            column = _free(card, column)  # Phone 1 of the kind Mobile, beside a Mobile column
        card[column] = text
    if categories:
        card["Categories"] = ",".join(filter(None, [card.get("Categories", ""), *categories]))
    if extra:
        card["Note"] = "\n".join(filter(None, [card.get("Note", "")] + extra))
    parts_out = []
    for found in addresses.values():
        parts = [found["parts"].get(slot, "") for slot in _ADDRESS_SLOTS]
        if not any(parts):
            parts[2] = found["formatted"]  # 'Address 1 - Formatted' is all there is
        if any(parts):
            parts_out.append((found["type"], parts))
    return card, parts_out


def write_vcards(records: list[dict]) -> str:
    out = []
    for rec in records:
        card, addresses = _contact_row(rec)
        full = card.get("Name") or " ".join(card.get(k, "") for k in ("First name", "Last name")).strip()
        full = full or next((card[k] for k in ("Organization", "Email", "Work email", "Home email", "Phone", "Mobile",
                                               "Work phone", "Home phone") if card.get(k)), "")
        if not full:
            continue
        lines = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{_escape(full)}"]
        n = [card.get(k, "") for k in ("Last name", "First name", "Middle name", "Prefix", "Suffix")]
        if not any(n) and "Name" in card and " " in card["Name"]:
            first, _, last = card["Name"].rpartition(" ")
            n = [last, first, "", "", ""]
        lines.append("N:" + ";".join(_escape(x) for x in n))
        for col, v in card.items():
            base = re.sub(r" \d+$", "", col)
            v = _escape(v)
            if base in ("Email", "Work email", "Home email"):
                kind = {"Work email": "WORK", "Home email": "HOME"}.get(base, "INTERNET")
                lines.append(f"EMAIL;TYPE={kind}:{v}")
            elif base in ("Mobile", "Phone", "Work phone", "Home phone", "Fax"):
                kind = {"Mobile": "CELL", "Work phone": "WORK", "Home phone": "HOME", "Fax": "FAX"}.get(base, "VOICE")
                lines.append(f"TEL;TYPE={kind}:{v}")
            elif base in ("Address", "Home address", "Work address"):
                kind = {"Home address": ";TYPE=HOME", "Work address": ";TYPE=WORK"}.get(base, "")
                lines.append(f"ADR{kind}:;;{v};;;;")
            elif base == "Organization":
                dept = _escape(card.get("Department", ""))
                lines.append(f"ORG:{v}" + (f";{dept}" if dept else ""))
            elif base in ("Nickname", "Title", "Role", "Birthday", "Anniversary", "Note", "Categories", "Website"):
                prop = {"Nickname": "NICKNAME", "Title": "TITLE", "Role": "ROLE", "Birthday": "BDAY",
                        "Anniversary": "ANNIVERSARY", "Note": "NOTE", "Categories": "CATEGORIES",
                        "Website": "URL"}[base]
                lines.append(f"{prop}:{v.replace(chr(92) + ',', ',').replace(_COMMA, chr(92) + ',') if prop == 'CATEGORIES' else v}")
        for kind, parts in addresses:  # one ADR per address, its parts in RFC 2426's order
            lines.append("ADR" + (f";TYPE={kind}" if kind else "") + ":" + ";".join(_escape(p) for p in parts))
        lines.append("END:VCARD")
        out.append("\r\n".join(_fold(line) for line in lines))
    if not out:
        raise ConversionError("No contacts found: the table needs a name, email or phone column")
    return "\r\n".join(out) + "\r\n"


# ---- iCalendar

def _ics_when(value: str, params: dict) -> tuple[str, bool]:
    """('2026-10-25T14:00:00Z', all_day=False) from DTSTART/DTEND."""
    v = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", v):
        return f"{v[:4]}-{v[4:6]}-{v[6:8]}", True
    m = re.fullmatch(r"(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)(Z?)", v)
    if not m:
        return v, False
    return f"{m[1]}-{m[2]}-{m[3]}T{m[4]}:{m[5]}:{m[6]}{m[7]}", False


def _duration(text: str) -> dt.timedelta | None:
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", text.strip())
    if not m:
        return None
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    delta = dt.timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
    return -delta if m[1] == "-" else delta


def _shift(when: str, delta: dt.timedelta) -> str:
    z = when.endswith("Z")
    try:
        t = dt.datetime.fromisoformat(when.rstrip("Z"))
    except ValueError:
        return ""
    if len(when) == 10:
        return (t + delta).date().isoformat()
    return (t + delta).isoformat() + ("Z" if z else "")


def _counted(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _calendar_person(params: dict, value: str) -> str:
    address = re.sub(r"^mailto:", "", value, flags=re.IGNORECASE)
    name = re.sub(r"\^([\^'nN])", lambda m: {"^": "^", "'": '"', "n": "\n"}[m[1].lower()],
                  params.get("CN", ""))
    if not name:
        return f"<{address}>" if ";" in address else address
    if any(c in name for c in ',;:"<>\\'):
        name = f'"{quote(name)}"'
    return f"{name} <{address}>"


def _calendar_people_lines(prop: str, people: str) -> list[str]:
    lines = []
    # A semicolon separates people unless it belongs to a quoted name or an address.
    for entry in re.findall(r'(?:[^";<]|"(?:\\.|[^"\\])*"|<[^>]*>)+', people):
        entry = entry.strip()
        name, bracket, address = entry.rpartition("<")
        name = unquote(name.strip()) if bracket else ""
        address = address.removesuffix(">").strip()
        if not address or "\n" in address or "\r" in address:
            continue
        if not re.match(r"^[a-z][a-z0-9+.-]*:", address, re.IGNORECASE):
            if "@" not in address:
                continue  # Older tables may contain just a display name.
            address = f"mailto:{address}"
        param = ""
        if name:
            name = name.replace("^", "^^").replace('"', "^'").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "^n")
            param = f';CN="{name}"' if any(c in name for c in ",;:") else f";CN={name}"
        lines.append(f"{prop}{param}:{address}")
    return lines


def _reminder_minutes(alarm: dict) -> int | None:
    """How long before the start a VALARM goes off, or None for one that a table can't hold."""
    params, trigger = alarm.get("TRIGGER", ({}, ""))
    if (alarm.get("ACTION", ({}, ""))[1].upper() != "DISPLAY" or "REPEAT" in alarm
            or params.get("RELATED", "").upper() == "END"):
        return None
    try:
        delta = _duration(trigger)
    except (OverflowError, ValueError):  # a number too big for a duration
        return None
    minute = dt.timedelta(minutes=1)
    if delta is None or delta > dt.timedelta(0) or delta % minute:
        return None  # a fixed date and time, after the start, or not in whole minutes
    return -(delta // minute)


def read_events(text: str) -> list[dict]:
    tasks = len(_components(text, "VTODO"))
    journals = len(_components(text, "VJOURNAL"))
    if tasks or journals:
        left = []
        if tasks:
            left.append(_counted(tasks, "task", "tasks"))
        if journals:
            left.append(_counted(journals, "journal entry", "journal entries"))
        note(f"{' and '.join(left)} {'was' if tasks + journals == 1 else 'were'} left out: "
             "tables hold events only")
    events = []
    left_out = 0
    for lines, alarms in _components(text, "VEVENT"):
        rec: dict = {}
        props = {}
        attendees, categories, exclusions = [], [], []
        for name, params, value in lines:
            props.setdefault(name, (params, value))
            if name == "ATTENDEE":
                attendees.append(_calendar_person(params, value))
            elif name == "CATEGORIES":
                categories.append(value)  # Keep escaped commas inside a category.
            elif name == "EXDATE":
                exclusions.extend((_ics_when(item, params)[0], params.get("TZID")) for item in value.split(","))
        if attendees:
            rec["Attendees"] = "; ".join(attendees)
        if categories:
            rec["Categories"] = ",".join(categories)
        if "SUMMARY" in props:
            rec["Subject"] = _unescape(props["SUMMARY"][1])
        all_day = False
        if "DTSTART" in props:
            params, value = props["DTSTART"]
            rec["Start"], all_day = _ics_when(value, params)
            if params.get("TZID"):
                rec["Time zone"] = params["TZID"]
        if exclusions:
            dates, floating = [], []
            event_zone = rec.get("Time zone")
            for date, zone in exclusions:
                if event_zone and not zone and "T" in date and not date.endswith("Z"):
                    floating.append(date)
                else:
                    dates.append(f"{date}[{zone}]" if zone and zone != event_zone else date)
            rec["Excluded dates"] = ", ".join(dates)
            rec["Floating excluded dates"] = ", ".join(floating)
        if "DTEND" in props:
            end, _ = _ics_when(props["DTEND"][1], props["DTEND"][0])
        elif "DURATION" in props and "Start" in rec and _duration(props["DURATION"][1]):
            end = _shift(rec["Start"], _duration(props["DURATION"][1]))
        else:
            end = ""
        if end and all_day:  # iCalendar's all-day end is the day after; people write the last day
            end = _shift(end, dt.timedelta(days=-1))
        if end:
            rec["End"] = end
        rec["All day"] = "yes" if all_day else ""
        for prop, col in (("LOCATION", "Location"), ("DESCRIPTION", "Description"), ("STATUS", "Status"),
                          ("RRULE", "Repeat"), ("UID", "UID")):
            if prop in props:
                rec[col] = _unescape(props[prop][1]) if prop not in ("RRULE",) else props[prop][1]
        if "ORGANIZER" in props:
            params, value = props["ORGANIZER"]
            rec["Organizer"] = _calendar_person(params, value)
        if "URL" in props:
            rec["URL"] = props["URL"][1]  # a URI: its commas and semicolons aren't escaped
        for alarm in alarms:
            if alarm.get("ACTION", ({}, ""))[1].upper() == "NONE":
                continue  # Apple's way of saying that the event has no reminder
            minutes = _reminder_minutes(alarm)
            if minutes is None or "Reminder" in rec:
                left_out += 1
                continue
            rec["Reminder"] = minutes
            if "DESCRIPTION" in alarm:
                rec["Reminder text"] = _unescape(alarm["DESCRIPTION"][1])
        events.append({k: v for k, v in rec.items() if v != ""} | {"All day": rec["All day"]})
    if left_out:
        note(f"{_counted(left_out, 'reminder was', 'reminders were')} left out: tables hold one display reminder "
             "per event, not repeated and in whole minutes before the start")
    return events


_DATE_FORMATS = (
    "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%d.%m.%Y", "%Y/%m/%d",
    "%d %b %Y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%d-%b-%Y", "%d %B %Y",
)
_DAY_FIRST_FORMATS = (
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d",
    "%d %b %Y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%d-%b-%Y", "%d %B %Y",
)
_DAY_FIRST_HINT = re.compile(r"^\s*(\d{1,2})([/-])(\d{1,2})\2(\d{2}|\d{4})(?!\d)")  # Supported numeric date-order evidence; not ISO.
_TIME_FORMATS = ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M:%S %p", "%I:%M%p")


def _day_order(values: list[str]) -> tuple[bool, str | None, tuple[str, str] | None]:
    """Decide day-first from supported numeric date cells in a table.

    A first number over 12 (and a valid month second) means day first; a second over 12
    (with a valid month first) means month first. Two-digit years count only for the
    month-first format currently parsed. A malformed pair such as 99/99/2026 cannot
    decide the table. Returns (day_first, month_cell, ambiguous) -- the cells to quote
    when reporting a month-first default or a table that holds both orders.
    """
    day, month, day_cell, month_cell, ambiguous = False, False, None, None, None
    for value in values:
        m = _DAY_FIRST_HINT.search(str(value))
        if not m:
            continue
        a, b = int(m[1]), int(m[3])
        if len(m[4]) == 2 and not (m[2] == "/" and 1 <= a <= 12 and 12 < b <= 31):
            continue  # Only month-first two-digit years with slashes are currently parsed.
        if 12 < a <= 31 and 1 <= b <= 12:
            day, day_cell = True, str(value)
            if month and ambiguous is None:
                ambiguous = (str(value), month_cell)
        elif 12 < b <= 31 and 1 <= a <= 12:
            month, month_cell = True, str(value)
            if day and ambiguous is None:
                ambiguous = (day_cell, str(value))
    return day, month_cell, ambiguous


def _parse_when(date: str, time: str = "", formats: tuple[str, ...] = _DATE_FORMATS) -> tuple[dt.datetime | dt.date | None, bool]:
    """(value, is_utc) from a table's date (+ time) cells, using the table's date order."""
    date, time = str(date).strip(), str(time).strip()
    if not date:
        return None, False
    utc = date.endswith(("Z", "+00:00"))
    try:
        t = dt.datetime.fromisoformat(date)
        if t.tzinfo is not None:
            t = t.astimezone(dt.UTC).replace(tzinfo=None)
            utc = True
        if len(date) == 10 and not time:
            return t.date(), False
        day = t
    except ValueError:
        day = next((dt.datetime.strptime(date, f) for f in formats if _try(date, f)), None)  # noqa: DTZ007 - floating time
        if day is None:
            return None, False
        if not time:
            return day.date(), False
    if time:
        clock = next((dt.datetime.strptime(time.upper(), f)  # noqa: DTZ007 - floating time
                      for f in _TIME_FORMATS if _try(time.upper(), f)), None)
        if clock:
            day = day.replace(hour=clock.hour, minute=clock.minute, second=clock.second)
    return day, utc


def _try(text: str, fmt: str) -> bool:
    try:
        dt.datetime.strptime(text, fmt)  # noqa: DTZ007 - only checks the format
        return True
    except ValueError:
        return False


def _ics_value(v, utc: bool, zone: str = "") -> tuple[str, str]:
    """(params, value) for a date or a local/UTC date-time."""
    if isinstance(v, dt.datetime):
        params = ""
        if zone and not utc:
            if any(c in zone for c in '\r\n"'):
                raise ConversionError("Invalid time zone in the calendar table")
            params = f';TZID="{zone}"' if any(c in zone for c in ",;:") else f";TZID={zone}"
        return params, v.strftime("%Y%m%dT%H%M%S") + ("Z" if utc else "")
    return ";VALUE=DATE", v.strftime("%Y%m%d")


_NEXT_EXCLUSION = re.compile(r"[^,\[\]]+(?=,|\[|$)")


def _excluded_dates(cell: str, formats: tuple[str, ...]) -> list[str]:
    """Split the date list, keeping commas inside a bracketed time zone name."""
    dates = []
    start = 0
    depth = 0
    for i, char in enumerate(cell):
        if char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
        elif char == ",":
            if depth:
                # A literal unmatched '[' in a zone must not swallow the next date.
                match = _NEXT_EXCLUSION.match(cell, i + 1) if cell[i - 1] == "]" else None
                if not match or _parse_when(match[0], formats=formats)[0] is None:
                    continue
                depth = 0
            dates.append(cell[start:i])
            start = i + 1
    dates.append(cell[start:])
    return dates


def write_events(records: list[dict]) -> str:
    now = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Crisp Tech//Latheport//EN", "CALSCALE:GREGORIAN"]
    count = 0

    def when_cell(rec: dict, *names: str) -> str:
        cell = {_norm(k): str(v) for k, v in rec.items()}
        return next((cell[n] for n in names if cell.get(n)), "")

    date_cells = [cell for rec in records for cell in (
        when_cell(rec, "start", "start date", "begin", "date", "dtstart"),
        when_cell(rec, "end", "end date", "dtend"),
    )]
    day_first, month_cell, ambiguous = _day_order(date_cells)
    if ambiguous:
        raise ConversionError(
            f"Mixed date order in the table: {ambiguous[0]!r} and {ambiguous[1]!r} disagree")
    formats = _DAY_FIRST_FORMATS if day_first else _DATE_FORMATS
    if not day_first and not month_cell:
        example = next((c for c in date_cells if _DAY_FIRST_HINT.search(c)), None)
        if example:
            note(f"Dates like {example} were read as month/day")
    skipped = left_out = 0
    for rec in records:
        cell = {_norm(k): str(v) for k, v in rec.items()}

        def pick(*names: str, cell: dict = cell) -> str:
            return next((cell[n] for n in names if cell.get(n)), "")
        start, utc = _parse_when(pick("start", "start date", "begin", "date", "dtstart"), pick("start time"), formats)
        if start is None:
            skipped += 1
            continue
        end, end_utc = _parse_when(pick("end", "end date", "dtend"), pick("end time"), formats)
        all_day = pick("all day", "all day event").lower() in ("yes", "true", "1", "y", "x")
        if all_day or not isinstance(start, dt.datetime):
            start = start.date() if isinstance(start, dt.datetime) else start
            last = (end.date() if isinstance(end, dt.datetime) else end) or start
            end = last + dt.timedelta(days=1)  # back to iCalendar's exclusive end
        tz = pick("time zone", "timezone", "tzid")
        lines += ["BEGIN:VEVENT", f"UID:{pick('uid') or f'{uuid.uuid4()}@latheport'}", f"DTSTAMP:{now}"]
        for prop, value, is_utc in (("DTSTART", start, utc), ("DTEND", end, end_utc)):
            if value is None:
                continue
            params, text = _ics_value(value, is_utc, tz)
            lines.append(f"{prop}{params}:{text}")
        for col, prop in (("subject", "SUMMARY"), ("location", "LOCATION"), ("description", "DESCRIPTION"),
                          ("status", "STATUS")):
            value = pick(col, *(("title", "summary", "name") if col == "subject" else ()))
            if value:
                lines.append(f"{prop}:{_escape(value)}")
        repeat = pick("repeat", "rrule")
        if repeat.upper().startswith("FREQ="):
            lines.append(f"RRULE:{repeat}")
        lines.extend(_calendar_people_lines("ORGANIZER", pick("organizer")))
        lines.extend(_calendar_people_lines("ATTENDEE", pick("attendees")))
        if categories := pick("categories"):
            categories = re.sub(r"\r\n?|\n", lambda _: r"\n", categories)
            lines.append(f"CATEGORIES:{categories}")
        for dates, default_zone in ((pick("excluded dates", "exdate"), tz), (pick("floating excluded dates"), "")):
            for entry in _excluded_dates(dates, formats):
                entry = entry.strip()
                if not entry:
                    continue
                date, bracket, zone = entry.partition("[")
                value, is_utc = _parse_when(date, formats=formats)
                if value is None or (bracket and not zone.endswith("]")):
                    raise ConversionError(f"Could not read excluded date {entry!r}")
                zone = zone.removesuffix("]") if bracket else default_zone
                params, text = _ics_value(value, is_utc, zone)
                lines.append(f"EXDATE{params}:{text}")
        if url := pick("url").strip():
            if re.search(r"[\r\n]", url):
                note("Links with a line break in them were left out: an event holds one link")
            else:
                lines.append(f"URL:{url}")
        if minutes := pick("reminder").strip():
            if re.fullmatch(r"[0-9]+", minutes):
                message = pick("reminder text", "subject", "title", "summary", "name") or "Reminder"
                lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"TRIGGER:-PT{minutes}M",
                          f"DESCRIPTION:{_escape(message)}", "END:VALARM"]
            else:
                left_out += 1
        lines.append("END:VEVENT")
        count += 1
    if not count:
        raise ConversionError("No events found: the table needs a Start (or Start Date) column")
    if skipped:
        note(f"{skipped} row had no date Latheport could read and was left out" if skipped == 1
             else f"{skipped} rows had no date Latheport could read and were left out")
    if left_out:
        note(f"{_counted(left_out, 'reminder was', 'reminders were')} left out: "
             "the Reminder column takes whole minutes before the start")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


@converter(inputs={"vcf", "ics"}, outputs={"csv", "json"})
def to_table(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    text = read_text(src)
    records = read_vcards(text) if src_fmt == "vcf" else read_events(text)
    if not records:
        raise ConversionError("No contacts found in this file" if src_fmt == "vcf" else "No events found in this file")
    _records_out(records, dst, dst_fmt)


@converter(inputs={"csv", "json"}, outputs={"vcf", "ics"}, cost=2)
def from_table(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    records = _records_in(src, src_fmt)
    text = write_vcards(records) if dst_fmt == "vcf" else write_events(records)
    dst.write_bytes(text.encode("utf-8"))

