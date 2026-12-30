import json
import logging

from umbrella.logging_config import JsonFormatter


def test_json_formatter_outputs_structured_extras():
    record = logging.LogRecord("umbrella.test", logging.INFO, __file__, 1, "hello", (), None)
    record.listing_id = 7
    output = json.loads(JsonFormatter().format(record))
    assert output["level"] == "INFO"
    assert output["logger"] == "umbrella.test"
    assert output["message"] == "hello"
    assert output["listing_id"] == 7
