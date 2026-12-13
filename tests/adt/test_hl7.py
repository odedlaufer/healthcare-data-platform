"""HL7v2 building, parsing and MLLP framing for the ADT feed (FR-ADT1, FR-ADT2)."""

from datetime import UTC, date, datetime

import pytest

from adt import hl7

PATIENT = hl7.Patient(
    mrn="MRN|42^7",
    family_name="O'Brien",
    given_names="Ada Mae",
    birth_date=date(1960, 3, 15),
    gender="female",
    address_line="1 Test Way",
    city="Framingham",
    state="MA",
    postal_code="01701",
    phone="555-0100",
)
ADMIT = datetime(2026, 1, 5, 9, 30, tzinfo=UTC)


def _event(kind: str = "A02") -> hl7.AdtEvent:
    return hl7.AdtEvent(
        event_type=kind,
        event_at=datetime(2026, 1, 6, 14, 0, 5, tzinfo=UTC),
        visit_id="enc-1",
        patient_class="I",
        unit="ICU",
        bed="ICU-03",
        admit_at=ADMIT,
        prior_unit="MED",
        prior_bed="MED-11",
    )


def test_a_built_message_parses_back_to_its_fields() -> None:
    message = hl7.parse(hl7.build_adt(_event(), PATIENT, "HA000000001"))
    assert message.control_id == "HA000000001"
    assert message.event_type == "A02"
    assert message.field("MSH", 1) == "|"
    assert message.field("MSH", 2) == hl7.ENCODING
    assert message.field("MSH", 12) == hl7.VERSION
    assert message.field("PID", 3) == "MRN|42^7"
    assert message.field("PID", 5, 1) == "O'Brien"
    assert message.field("PID", 5, 2) == "Ada Mae"
    assert message.field("PID", 7) == "19600315"
    assert message.field("PID", 8) == "F"
    assert message.field("PV1", 2) == "I"
    assert (message.field("PV1", 3, 1), message.field("PV1", 3, 3)) == ("ICU", "ICU-03")
    assert (message.field("PV1", 6, 1), message.field("PV1", 6, 3)) == ("MED", "MED-11")
    assert message.field("PV1", 19) == "enc-1"
    assert hl7.parse_timestamp(message.field("PV1", 44)) == ADMIT
    assert hl7.parse_timestamp(message.field("EVN", 2)) == _event().event_at


def test_delimiters_in_values_are_escaped() -> None:
    text = hl7.build_adt(_event(), PATIENT, "HA1")
    pid = next(line for line in text.split("\r") if line.startswith("PID|"))
    assert "MRN\\F\\42\\S\\7" in pid
    assert hl7.unescape(hl7.escape("a|b^c&d~e\\f")) == "a|b^c&d~e\\f"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "no MSH"),
        ("PID|1||x\r", "no MSH"),
        ("MSH|^~\\&|A|B|C|D|20260101000000||ADT^A01|||2.5.1\rEVN|A01|20260101000000\r", "MSH-10"),
        ("MSH|^~\\&|A|B|C|D|20260101000000||ORU^R01|1|P|2.5.1\r", "not an ADT"),
        (
            "MSH|^~\\&|A|B|C|D|20260101000000||ADT^A01|1|P|2.5.1\rEVN|A01|x\rPID|1\rPV1|1\r",
            "timestamp",
        ),
        ("MSH|^~\\&|A|B|C|D|20260101000000||ADT^A01|1|P|2.5.1\rEVN|A01|20260101000000\r", "no PID"),
    ],
)
def test_invalid_messages_are_refused_with_a_reason(text: str, reason: str) -> None:
    with pytest.raises(hl7.HL7Error, match=reason):
        hl7.parse(text)


def test_acknowledgements_name_the_message_they_answer() -> None:
    received = hl7.parse(hl7.build_adt(_event(), PATIENT, "HA7"))
    ack = hl7.acknowledgement("AE", "HA7", "bad bed", received)
    segments = ack.split("\r")
    assert segments[1] == "MSA|AE|HA7|bad bed"
    assert segments[0].split("|")[4] == "HOSPITAL_A_ADT"


def test_mllp_frames_split_across_reads_are_reassembled() -> None:
    first, second = (
        hl7.build_adt(_event("A01"), PATIENT, "1"),
        hl7.build_adt(_event(), PATIENT, "2"),
    )
    stream = b"noise" + hl7.frame(first) + hl7.frame(second)
    decoder = hl7.MllpDecoder()
    received = [m for i in range(0, len(stream), 7) for m in decoder.feed(stream[i : i + 7])]
    assert received == [first, second]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("20260105093000+0000", ADMIT),
        ("20260105113000+0200", ADMIT),
        ("20260105093000", ADMIT),
        ("202601050930", ADMIT),
    ],
)
def test_timestamps_are_read_as_utc(text: str, expected: datetime) -> None:
    assert hl7.parse_timestamp(text) == expected


def test_an_acknowledgement_reads_back_its_code_id_and_text() -> None:
    assert hl7.parse_ack(hl7.acknowledgement("AR", "C|1", "bad ^ field")) == (
        "AR",
        "C|1",
        "bad ^ field",
    )
    with pytest.raises(hl7.HL7Error):
        hl7.parse_ack("MSH|^~\\&|x\r")
