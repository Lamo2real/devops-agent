"""Amazon Transcribe's side of the event stream format, for the voice tests. botocore can only
read the format, so everything written here is read back by botocore before it is used."""

import json
import struct
from binascii import crc32

from botocore.eventstream import EventStreamBuffer


def read(data: bytes) -> list:
    """Every message in these bytes, checked by botocore (lengths, both checksums, headers)."""
    buffer = EventStreamBuffer()
    buffer.add_data(data)
    messages = list(buffer)
    assert sum(m.prelude.total_length for m in messages) == len(data), "bytes left over"
    return messages


def write(headers: dict[str, str], payload: bytes, raw_headers: bytes = b"") -> bytes:
    packed = raw_headers + b"".join(
        struct.pack("!B", len(name)) + name.encode() + b"\x07" + struct.pack("!H", len(value.encode())) + value.encode()
        for name, value in headers.items())
    prelude = struct.pack("!II", 16 + len(packed) + len(payload), len(packed))
    body = prelude + struct.pack("!I", crc32(prelude)) + packed + payload
    data = body + struct.pack("!I", crc32(body))
    [message] = read(data)
    assert message.payload == payload
    return data


def transcript(items: list[tuple[str, float, float]], result: str = "r1", partial: bool = False) -> bytes:
    """What was heard: (word or mark, start, end), as Transcribe's TranscriptEvent."""
    return write({":event-type": "TranscriptEvent", ":content-type": "application/json", ":message-type": "event"}, json.dumps({
        "Transcript": {"Results": [{
            "ResultId": result, "IsPartial": partial, "StartTime": items[0][1], "EndTime": items[-1][2], "LanguageCode": "en-US",
            "Alternatives": [{"Transcript": " ".join(i[0] for i in items), "Items": [
                {"Content": word, "StartTime": start, "EndTime": end, "VocabularyFilterMatch": False,
                 "Type": "pronunciation" if any(c.isalnum() for c in word) else "punctuation"} for word, start, end in items]}],
        }]},
    }).encode())


def refusal(kind: str) -> bytes:
    return write({":exception-type": kind, ":content-type": "application/json", ":message-type": "exception"},
                 json.dumps({"Message": "simulated"}).encode())
