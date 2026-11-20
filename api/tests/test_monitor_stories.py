"""Proves del bloc 4: "Sota el capó" agrupa les ordres en "què ha passat a l'app"."""

import asyncio

from app.repositories.usuaris_repo import TripInfo
from app.services import monitor
from app.services.monitor_stories import Item, Lookup, StoryBuilder, describe


async def _trips(ids):
    return {"demo-R11-0905": TripInfo("R11", "09:05", "Girona", "Barcelona-Sants")}


async def _users(ids):
    return {46: "jordi"}


async def _author(report_id):
    return "jordi"


def _items(client, *commands, start=100.0):
    items = []
    for n, argv in enumerate(commands):
        event = monitor.classify(start + n * 0.001, client, list(argv))
        if event:
            items.append(Item(event, list(argv)))
    return items


def _story(client, *commands):
    return asyncio.run(describe(_items(client, *commands), Lookup(_trips, _users, _author)))


def test_a_new_report_is_one_story_with_plain_steps():
    story = _story(
        "api",
        ["INCRBY", "ratelimit:46", "1"],
        ["EXPIRE", "ratelimit:46", "600"],
        ["HSET", "incident:504", "report_id", "504", "trip_id", "demo-R11-0905", "user_id", "46", "alias", "jordi",
         "category", "retard", "observed_delay_min", "8"],
        ["EXPIRE", "incident:504", "21600"],
        ["ZADD", "trip:demo-R11-0905:reports", "1795167994272", "504"],
        ["XADD", "stream:reports", "MAXLEN", "~", "100000", "*", "report_id", "504"],
        ["PUBLISH", "trip:demo-R11-0905", '{"type": "report"}'],
    )
    assert story["icon"] == "report"
    assert story["title"] == "jordi avisa que el R11 de les 09:05 va 8 min tard"
    texts = [s["text"] for s in story["steps"]]
    assert len(texts) == 5                                   # les caducitats van amb el pas anterior
    assert texts[1].startswith("Guarda el report")
    assert texts[0].endswith("S'esborrarà sol d'aquí a 10 minuts.")
    assert "6 hores" in texts[1]
    assert story["count"] == 7
    assert story["steps"][1]["commands"][0].startswith("HSET incident:504")


def test_votes_and_automatic_checks():
    vote = _story("api", ["HINCRBY", "incident:504", "confirmations", "1"], ["PUBLISH", "trip:demo-R11-0905", "{}"])
    assert vote["title"] == "Algú confirma el report de jordi"

    check = _story(
        "reputation",
        ["ZREM", "rep:pending", "504"],
        ["ZADD", "rep:ranking", "0.8125", "46"],
        ["HSET", "incident:504", "status", "descartat"],
        ["PUBLISH", "trip:demo-R11-0905", '{"type": "vots", "status": "descartat"}'],
    )
    assert check["icon"] == "check"
    assert check["title"] == "Comprovació automàtica: el report de jordi no era cert ✗"
    assert "0,81" in check["steps"][1]["text"]


def test_reading_screens_and_worker_waits():
    view = _story("api", ["HMGET", "train:demo-R11-0905", "status", "delay_s"],
                  ["ZREVRANGE", "trip:demo-R11-0905:reports", "0", "-1"])
    assert view["title"] == "Algú obre la pantalla del R11 de les 09:05"

    profile = _story("api", ["ZSCORE", "rep:ranking", "46"], ["ZREVRANK", "rep:ranking", "46"], ["ZCARD", "rep:ranking"])
    assert profile["icon"] == "profile"

    wait = _story("history", ["XREADGROUP", "GROUP", "history", "h", "BLOCK", "5000", "STREAMS", "stream:feed", ">"])
    assert wait["quiet"] and wait["icon"] == "wait"


def test_builder_splits_by_time_and_by_service():
    builder = StoryBuilder()
    for item in _items("api", ["ZSCORE", "rep:ranking", "1"], ["ZCARD", "rep:ranking"], start=10.0):
        builder.add(item.event, item.argv)
    for item in _items("reputation", ["ZRANGE", "rep:pending", "0", "-1"], start=10.001):
        builder.add(item.event, item.argv)
    for item in _items("api", ["ZSCORE", "rep:ranking", "2"], start=11.0):  # 1 s després: una altra acció
        builder.add(item.event, item.argv)
    ready = builder.take_ready(now=11.5)
    assert [len(story) for story in ready] == [2, 1, 1]
    assert builder.take_ready(now=12) == []


def test_publish_closes_the_action():
    builder = StoryBuilder()
    commands = (["HINCRBY", "incident:504", "confirmations", "1"], ["PUBLISH", "trip:demo-R11-0905", "{}"],
                ["HGETALL", "incident:504"])  # els mòbils tornen a carregar: ja és una altra acció
    for item in _items("api", *commands, start=20.0):
        builder.add(item.event, item.argv)
    ready = builder.take_ready(now=21)
    assert [len(story) for story in ready] == [2, 1]


def test_phones_refreshing_after_a_notice():
    lookup = Lookup(_trips, _users, _author)
    vote = _items("api", ["HINCRBY", "incident:504", "confirmations", "1"], ["PUBLISH", "trip:demo-R11-0905", "{}"],
                  start=30.0)
    refresh = _items("api", ["HMGET", "train:demo-R11-0905", "status"], start=30.2)
    later = _items("api", ["HMGET", "train:demo-R11-0905", "status"], start=40.0)
    asyncio.run(describe(vote, lookup))
    assert asyncio.run(describe(refresh, lookup))["title"] == "Els mòbils que tenen obert el R11 de les 09:05 s'actualitzen sols"
    assert asyncio.run(describe(later, lookup))["title"] == "Algú obre la pantalla del R11 de les 09:05"


def test_worker_rechecking_a_pending_report_is_quiet():
    recheck = _story(
        "reputation",
        ["ZRANGEBYSCORE", "rep:pending", "-inf", "1795169237136", "WITHSCORES"],
        ["TS.RANGE", "ts:delay:demo-R11-0905", "1", "2"],
        ["HMGET", "train:demo-R11-0905", "status", "delay_s"],
        ["ZMSCORE", "rep:ranking", "46"],
        ["ZADD", "rep:pending", "XX", "1795169267136", "504"],
    )
    assert recheck["quiet"] and recheck["icon"] == "wait"
    assert "puntualitat" not in recheck["title"]

    new = _story("reputation", ["ZADD", "rep:pending", "NX", "1795169237136", "504"])
    assert new["title"] == "Un report nou queda pendent de comprovar" and not new["quiet"]
