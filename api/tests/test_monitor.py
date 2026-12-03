"""Proves del bloc 4: com "Sota el capó" llegeix i explica les ordres de MONITOR."""

from app.services import monitor


def test_parse_monitor_line_keeps_arguments_with_spaces_and_quotes():
    line = '1732003204.123456 [0 172.18.0.9:51234] "PUBLISH" "trip:R11-0805" "{\\"type\\": \\"vots\\"}"'
    when, client, argv = monitor.parse_monitor_line(line)
    assert when == 1732003204.123456
    assert client == "172.18.0.9:51234"
    assert argv == ["PUBLISH", "trip:R11-0805", '{"type": "vots"}']
    assert monitor.parse_monitor_line("OK") is None


def test_parse_monitor_line_turns_escaped_bytes_back_into_text():
    line = '1.5 [0 172.18.0.9:1] "HSET" "station:79404" "name" "Ma\\xc3\\xa7anet-Massanes" "x" "a\\\\b"'
    assert monitor.parse_monitor_line(line)[2] == ["HSET", "station:79404", "name", "Maçanet-Massanes", "x", "a\\b"]


def test_classify_explains_each_structure():
    e = monitor.classify(1.0, "reputation", ["ZADD", "rep:ranking", "0.83", "21"])
    assert (e.family, e.kind, e.bloc, e.write, e.quiet) == ("rep:ranking", "zset", 4, True, False)
    assert "ordenat" in e.text and e.args == "0.83 21"

    e = monitor.classify(1.0, "api", ["HMGET", "train:demo-R11-0805", "status", "delay_s"])
    assert (e.family, e.kind, e.write) == ("train", "hash", False)

    e = monitor.classify(1.0, "api", ["PUBLISH", "trip:demo-R11-0805", "{}"])
    assert e.family == "pubsub" and "trip:demo-R11-0805" in e.text

    e = monitor.classify(1.0, "api", ["TS.MRANGE", "0", "1", "FILTER", "kind=delay"])
    assert e.family == "ts" and e.key is None


def test_classify_marks_worker_waits_as_quiet_and_hides_noise():
    e = monitor.classify(1.0, "history", ["XREADGROUP", "GROUP", "history", "h1", "COUNT", "100", "BLOCK", "5000",
                                          "STREAMS", "stream:feed", ">"])
    assert e.key == "stream:feed" and e.quiet and "Worker d'històric" in e.text
    assert monitor.classify(1.0, "api", ["PING"]) is None
    assert monitor.classify(1.0, "api", ["ZADD", "capo:bench", "0.5", "1"]) is None  # la comparació no surt


def test_expire_text_says_when():
    e = monitor.classify(1.0, "api", ["EXPIRE", "incident:12", "21600"])
    assert "21600 s" in e.text
