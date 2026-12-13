"""HL7v2 for the ADT feed (FR-ADT1, FR-ADT2): build and parse messages, ACK and NAK, MLLP
framing.

Only what the feed uses: ADT A01/A02/A03/A04/A08 with MSH, EVN, PID and PV1, in HL7 v2.5.1
with the standard delimiters (``|^~\\&``) and segments ended by a carriage return. Times are
UTC, written as ``YYYYMMDDHHMMSS+0000``.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime

VERSION = "2.5.1"
SEGMENT_END = "\r"
FIELD = "|"
COMPONENT = "^"
ENCODING = "^~\\&"
EVENTS = ("A01", "A02", "A03", "A04", "A08")
# MLLP (HL7 v2 Minimal Lower Layer Protocol): <VT> message <FS><CR>.
START_BLOCK = b"\x0b"
END_BLOCK = b"\x1c\r"
_ESCAPES = (("\\", "\\E\\"), ("|", "\\F\\"), ("^", "\\S\\"), ("&", "\\T\\"), ("~", "\\R\\"))


class HL7Error(ValueError):
    """A message that is not valid HL7v2 for this feed."""


def escape(text: str) -> str:
    for raw, escaped in _ESCAPES:
        text = text.replace(raw, escaped)
    return text


def unescape(text: str) -> str:
    for raw, escaped in reversed(_ESCAPES):
        text = text.replace(escaped, raw)
    return text


def timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%d%H%M%S") + "+0000"


def parse_timestamp(text: str) -> datetime:
    """An HL7 DTM to the minute or second, with or without a UTC offset (none means UTC)."""
    digits, sign, offset = text, "", ""
    for marker in "+-":
        if marker in text[8:]:
            digits, _, offset = text.rpartition(marker)
            sign = marker
    patterns = {12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}
    if not digits.isdigit() or len(digits) not in patterns or (sign and len(offset) != 4):
        raise HL7Error(f"not an HL7 timestamp: {text!r}")
    try:
        moment = datetime.strptime(
            digits + sign + offset, patterns[len(digits)] + ("%z" if sign else "")
        )
    except ValueError as error:
        raise HL7Error(f"not an HL7 timestamp: {text!r}") from error
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def components(*values: str | None) -> str:
    return COMPONENT.join(escape(value or "") for value in values).rstrip(COMPONENT)


@dataclass(frozen=True, slots=True)
class Message:
    """A parsed message: segments as lists of raw (still escaped) fields."""

    segments: tuple[tuple[str, ...], ...]

    def segment(self, name: str) -> tuple[str, ...] | None:
        return next((s for s in self.segments if s[0] == name), None)

    def field(self, name: str, number: int, component: int = 1) -> str:
        """SEG-number.component, unescaped; "" when absent. MSH-1 is the field separator."""
        segment = self.segment(name)
        if segment is None:
            return ""
        index = number - 1 if name == "MSH" else number
        if index >= len(segment):
            return ""
        if name == "MSH" and number in (1, 2):
            return FIELD if number == 1 else segment[1]
        parts = segment[index].split(COMPONENT)
        return unescape(parts[component - 1]) if component <= len(parts) else ""

    @property
    def control_id(self) -> str:
        return self.field("MSH", 10)

    @property
    def event_type(self) -> str:
        return self.field("MSH", 9, 2)


def parse(text: str) -> Message:
    """Parse one message; HL7Error unless it is an ADT message of this feed's shape."""
    lines = [line for line in text.replace("\n", SEGMENT_END).split(SEGMENT_END) if line]
    if not lines or not lines[0].startswith("MSH" + FIELD):
        raise HL7Error("no MSH segment")
    if lines[0][4:8] != ENCODING:
        raise HL7Error("unexpected encoding characters")
    segments = tuple(tuple(line.split(FIELD)) for line in lines)
    message = Message(segments)
    if not message.control_id:
        raise HL7Error("MSH-10 (message control id) is empty")
    if message.field("MSH", 9) != "ADT" or message.event_type not in EVENTS:
        raise HL7Error(
            f"not an ADT event of this feed: {message.field('MSH', 9)}^{message.event_type}"
        )
    for name in ("EVN", "PID", "PV1"):
        if message.segment(name) is None:
            raise HL7Error(f"no {name} segment")
    parse_timestamp(message.field("EVN", 2))
    return message


@dataclass(frozen=True, slots=True)
class Patient:
    mrn: str
    family_name: str | None
    given_names: str | None
    birth_date: date | None
    gender: str | None
    address_line: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    phone: str | None = None


@dataclass(frozen=True, slots=True)
class AdtEvent:
    """One ADT event of a stay, with where the patient is after it."""

    event_type: str
    event_at: datetime
    visit_id: str
    patient_class: str
    unit: str
    bed: str
    admit_at: datetime
    discharge_at: datetime | None = None
    prior_unit: str | None = None
    prior_bed: str | None = None


GENDER_CODES = {"male": "M", "female": "F", "other": "O", "unknown": "U"}


def build_adt(
    event: AdtEvent, patient: Patient, control_id: str, facility: str = "HOSPITAL_A"
) -> str:
    sent = timestamp(event.event_at)
    msh = [
        "MSH",
        ENCODING,
        f"{facility}_ADT",
        facility,
        "HDP",
        "HDP",
        sent,
        "",
        components("ADT", event.event_type, f"ADT_{event.event_type}"),
        escape(control_id),
        "P",
        VERSION,
    ]
    evn = ["EVN", event.event_type, sent]
    pid = [
        "PID",
        "1",
        "",
        components(patient.mrn, "", "", facility, "MR"),
        "",
        components(patient.family_name, patient.given_names),
        "",
        patient.birth_date.strftime("%Y%m%d") if patient.birth_date else "",
        GENDER_CODES.get(patient.gender or "", "U"),
        "",
        "",
        components(patient.address_line, "", patient.city, patient.state, patient.postal_code),
        "",
        escape(patient.phone or ""),
    ]
    pv1 = ["PV1", "1", event.patient_class, components(event.unit, "", event.bed, facility)]
    pv1 += [""] * 2
    pv1.append(
        components(event.prior_unit, "", event.prior_bed, facility) if event.prior_unit else ""
    )
    pv1 += [""] * 12
    pv1.append(escape(event.visit_id))  # PV1-19 visit number
    pv1 += [""] * 24
    pv1.append(timestamp(event.admit_at))  # PV1-44 admit date/time
    pv1.append(timestamp(event.discharge_at) if event.discharge_at else "")  # PV1-45
    return SEGMENT_END.join(FIELD.join(segment) for segment in (msh, evn, pid, pv1)) + SEGMENT_END


def acknowledgement(
    code: str, control_id: str, text: str = "", received: Message | None = None
) -> str:
    """ACK with MSA-1 ``AA`` (accepted), ``AE`` (error) or ``AR`` (rejected)."""
    sender = received.field("MSH", 3) if received else ""
    sending_facility = received.field("MSH", 4) if received else ""
    msh = [
        "MSH",
        ENCODING,
        "HDP",
        "HDP",
        escape(sender),
        escape(sending_facility),
        timestamp(datetime.now(UTC)),
        "",
        components("ACK", received.event_type if received else "", "ACK"),
        escape(f"ACK{control_id}"[:20]),
        "P",
        VERSION,
    ]
    msa = ["MSA", code, escape(control_id), escape(text[:80])]
    return SEGMENT_END.join(FIELD.join(segment) for segment in (msh, msa)) + SEGMENT_END


def parse_ack(text: str) -> tuple[str, str, str]:
    """An acknowledgement's MSA-1 code, MSA-2 control id and MSA-3 text."""
    lines = [line for line in text.replace("\n", SEGMENT_END).split(SEGMENT_END) if line]
    msa = next((line.split(FIELD) for line in lines if line.startswith("MSA" + FIELD)), None)
    if msa is None or len(msa) < 3:
        raise HL7Error("no MSA segment in the acknowledgement")
    return msa[1], unescape(msa[2]), unescape(msa[3]) if len(msa) > 3 else ""


def frame(message: str) -> bytes:
    return START_BLOCK + message.encode() + END_BLOCK


class MllpDecoder:
    """Splits a byte stream into MLLP-framed messages; bytes outside a frame are dropped."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> Iterator[str]:
        self._buffer += data
        while True:
            start = self._buffer.find(START_BLOCK)
            if start < 0:
                self._buffer.clear()
                return
            end = self._buffer.find(END_BLOCK, start + 1)
            if end < 0:
                del self._buffer[:start]
                return
            payload = bytes(self._buffer[start + 1 : end])
            del self._buffer[: end + len(END_BLOCK)]
            yield payload.decode(errors="replace")
