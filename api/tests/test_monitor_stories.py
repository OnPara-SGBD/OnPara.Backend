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


# --- Blocs 1 i 2: els lots de Renfe i les pantalles de trajectes ------------------------

def _feed(trip, status="en_curs"):
    return ["XADD", "stream:feed", "MAXLEN", "~", "100000", "*", "type", "trip_update", "trip_id", trip,
            "route", "R11", "status", status, "delay_s", "60", "ts", "2026-12-03T08:00:00Z"]


def test_a_renfe_round_is_one_story_with_the_trains_counted():
    builder = StoryBuilder()
    commands = [_feed(f"5136J{n}R11") for n in range(70)] + [
        _feed("5136J99R11", status="finalitzat"),
        ["XADD", "stream:feed", "*", "type", "alert", "trip_id", "5136J1R11", "alert_id", "AVISO_1", "text", "Obres"],
        ["SET", "ingest:heartbeat", "2026-12-03T08:00:00Z", "EX", "90"],
    ]
    for item in _items("ingest", *commands, start=50.0):
        builder.add(item.event, item.argv)
    ready = builder.take_ready(now=60)
    assert len(ready) == 1                                   # més de 60 ordres, però és un sol lot
    story = asyncio.run(describe(ready[0], Lookup(_trips, _users, _author)))
    assert story["title"] == "Arriben les dades de Renfe: 70 trens en circulació, 1 ha acabat i 1 avís nou"
    assert not story["quiet"]
    step = story["steps"][0]
    assert step["count"] == 72 and len(step["commands"]) == 9
    assert step["commands"][-1] == "… i 64 ordres més com aquestes"


def test_the_live_worker_batch_sums_the_steps_and_does_not_split_on_publish():
    builder = StoryBuilder()
    commands = []
    for trip in ("5136J1R11", "5136J2R11", "5136J3R11"):
        commands += [["HGETALL", f"train:{trip}"], ["HSET", f"train:{trip}", "delay_s", "60"],
                     ["EXPIRE", f"train:{trip}", "7200"], ["GEOADD", "trains:geo", "2.1", "41.3", trip],
                     ["PUBLISH", "trains:all", "{}"], ["XACK", "stream:feed", "live", "1-0"]]
    for item in _items("live", *commands, start=70.0):
        builder.add(item.event, item.argv)
    ready = builder.take_ready(now=80)
    assert len(ready) == 1
    story = asyncio.run(describe(ready[0], Lookup(_trips, _users, _author)))
    assert story["title"] == "El mapa es posa al dia: 3 trens amb el retard i la posició d'ara"
    assert story["icon"] == "map" and not story["quiet"]
    assert [s["count"] for s in story["steps"]] == [3, 3, 3, 3, 3]
    assert story["steps"][1]["text"].endswith("S'esborrarà sol d'aquí a 2 hores.")
    assert story["steps"][3]["text"] == "Avisa a l'instant tots els mòbils que tenen el mapa obert."


def test_notifier_and_reminders():
    notice = _story("notifier", ["HGETALL", "train:demo-R11-0905"], ["PUBLISH", "trip:demo-R11-0905", "{}"])
    assert notice["title"] == "Canvia el retard del R11 de les 09:05: s'avisa al moment qui el segueix"

    aviso = '{"title": "El teu tren surt d\'aquí 15 min"}'
    reminder = _story("reminders", ["ZRANGEBYSCORE", "reminders:due", "-inf", "1"], ["ZREM", "reminders:due", "5"],
                      ["LPUSH", "avisos:46", aviso], ["LTRIM", "avisos:46", "0", "19"],
                      ["PUBLISH", "user:46:avisos", aviso])
    assert reminder["title"] == "jordi rep un avís: «El teu tren surt d'aquí 15 min»"
    assert not reminder["quiet"]

    waiting = _story("reminders", ["ZRANGEBYSCORE", "reminders:due", "-inf", "1", "LIMIT", "0", "50"])
    assert waiting["quiet"] and waiting["icon"] == "wait"


def test_searching_trains_says_if_the_answer_was_in_the_cache():
    async def stations(stop_id):
        return {"79300": "Girona", "71801": "Barcelona-Sants"}.get(stop_id)

    key = "cache:trips:abc123:79300:71801:2026-12-03"
    miss = [["GET", "horari:versio"], ["GET", key], ["SET", key, "[]", "EX", "21600"],
            ["ZADD", "user:46:searches", "1", "79300>71801"]]
    hit = [["GET", "horari:versio"], ["GET", key], ["ZADD", "user:46:searches", "2", "79300>71801"]]
    lookup = Lookup(_trips, _users, _author, stations)
    first = asyncio.run(describe(_items("api", *miss), lookup))
    assert first["title"] == "Algú busca trens de Girona a Barcelona-Sants (primer cop: es pregunta a PostgreSQL i es guarda)"
    again = asyncio.run(describe(_items("api", *hit, start=200.0), lookup))
    assert again["title"] == "Algú busca trens de Girona a Barcelona-Sants (la resposta ja era a la memòria cau)"
    assert not again["quiet"]


def test_a_screen_that_reloads_by_itself_is_quiet():
    lookup = Lookup(_trips, _users, _author)
    commands = [["ZRANGE", "trains:geo", "0", "-1"], ["HGETALL", "train:a"], ["HGETALL", "train:b"]]
    first = asyncio.run(describe(_items("api", *commands, start=300.0), lookup))
    assert first["title"] == "Un mòbil carrega el mapa: 2 trens" and not first["quiet"]
    again = asyncio.run(describe(_items("api", *commands, start=360.0), lookup))   # refetch cada 60 s
    assert again["quiet"]
    later = asyncio.run(describe(_items("api", *commands, start=600.0), lookup))
    assert not later["quiet"]


def test_new_keys_light_up_their_tiles():
    assert monitor.classify(1, "api", ["SUBSCRIBE", "trains:all"]).family == "pubsub"
    assert monitor.classify(1, "horari", ["HSET", "station:79300", "name", "Girona"]).family == "search"
    assert monitor.classify(1, "api", ["ZINCRBY", "stations:popular", "1", "79300"]).family == "searches"
    assert monitor.classify(1, "api", ["SET", "cache:map:lines:abc", "{}"]).family == "cache"
    assert monitor.classify(1, "ingest", ["SDIFF", "trains:seen", "trains:seen:nova"]).family == "seen"
    assert monitor.classify(1, "reminders", ["LPUSH", "avisos:4", "{}"]).kind == "list"
    assert monitor.classify(1, "api", ["SET", "user:4:counted:a>b", "1", "NX"]).family == "marks"
    assert monitor.classify(1, "reminders", ["ZRANGEBYSCORE", "reminders:due", "-inf", "1"]).quiet


def test_who_can_open_the_screen():
    assert monitor.can_watch("admin", "admin")
    assert monitor.can_watch("viatger", "demo")
    assert not monitor.can_watch("viatger", "jordi")
