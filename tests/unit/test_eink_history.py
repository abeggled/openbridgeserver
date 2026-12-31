"""Charts and gauges on e-ink displays: data, axes and drawing."""

import asyncio
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from obs.eink_history import History, HistoryRequest, bars, read_history, time_range, time_ticks, value_ticks
from obs.eink_widgets import Card, Reading, ValueGauge, history_request, widget_card
from obs.models.visu import WidgetInstance

ZURICH = ZoneInfo("Europe/Zurich")
# A Wednesday, shortly after midnight in Zurich but still Tuesday in UTC.
NOW = datetime(2026, 7, 14, 22, 30, tzinfo=UTC)


def history(points, *, hours=24, width=0, **overrides):
    start = NOW.timestamp() - hours * 3600
    values = {"points": tuple((start + offset, value, 1) for offset, value in points), "start": start, "end": NOW.timestamp()}
    return History(**(values | {"bar_seconds": width, "bar_origin": start, "zone": ZURICH} | overrides))


@pytest.mark.parametrize(
    ("preset", "start", "end"),
    [
        ("last_3h", "2026-07-14T19:30", "2026-07-14T22:30"),
        ("today", "2026-07-14T22:00", "2026-07-14T22:30"),
        ("this_week", "2026-07-12T22:00", "2026-07-14T22:30"),
        ("this_month", "2026-06-30T22:00", "2026-07-14T22:30"),
        ("yesterday", "2026-07-13T22:00", "2026-07-14T21:59"),
        ("last_week", "2026-07-05T22:00", "2026-07-12T21:59"),
        ("last_month", "2026-05-31T22:00", "2026-06-30T21:59"),
        ("unknown", "2026-07-07T22:30", "2026-07-14T22:30"),
    ],
)
def test_time_ranges_follow_the_local_calendar(preset, start, end):
    first, last = time_range(preset, NOW, ZURICH)
    assert (first.strftime("%Y-%m-%dT%H:%M"), last.strftime("%Y-%m-%dT%H:%M")) == (start, end)


@pytest.fixture
def plugin(monkeypatch):
    plugin = SimpleNamespace(query=AsyncMock(return_value=[]), aggregate=AsyncMock(return_value=[]))
    monkeypatch.setattr("obs.eink_history.get_history_plugin", lambda: plugin)
    monkeypatch.setattr("obs.eink_history.get_registry", lambda: Mock(get=lambda key: SimpleNamespace(unit="°C") if key.int else None))
    return plugin


async def read(preset, *, as_bars=False, identifier=None):
    return await read_history(HistoryRequest(identifier or str(uuid4()), preset, as_bars), NOW, ZURICH, "de-CH")


@pytest.mark.asyncio
async def test_short_ranges_use_sorted_raw_readings(plugin):
    plugin.query.return_value = [
        {"ts": "2026-07-14T22:00:00Z", "v": True},
        {"ts": "2026-07-14T21:00:00", "v": "2.5"},
        {"ts": "not a time", "v": 1},
        *({"ts": "2026-07-14T21:30:00Z", "v": value} for value in (None, "open", float("nan"), float("inf"), 1e300)),
    ]
    result = await read("last_3h")
    assert [(NOW.timestamp() - moment, value) for moment, value, _ in result.points] == [(5400, 2.5), (1800, 1)]
    assert result.unit == "°C" and result.bar_seconds == 0
    assert (await read("last_3h", as_bars=True)).bar_seconds == 3 * 3600 / 24
    assert (await read("last_24h", as_bars=True)).bar_seconds == 1800
    plugin.aggregate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("preset", "interval", "hours"), [("last_7d", "1h", 1), ("last_30d", "6h", 6), ("last_90d", "12h", 12)])
async def test_long_ranges_use_averages(plugin, preset, interval, hours):
    bucket = datetime(2026, 7, 14, 12, tzinfo=UTC)
    plugin.aggregate.return_value = [{"bucket": bucket, "v": 3, "n": 4}, {"bucket": bucket - timedelta(days=200), "v": 1}]
    line = await read(preset)
    assert plugin.aggregate.await_args.args[1:3] == ("avg", interval)
    # A line shows the average at the end of its interval, within the range.
    assert line.points == ((line.start, 1, 1), (min(bucket + timedelta(hours=hours), NOW).timestamp(), 3, 4))
    columns = await read(preset, as_bars=True)
    assert columns.points[1][0] == bucket.timestamp()
    assert columns.bar_seconds == hours * 3600 and columns.bar_origin % columns.bar_seconds == 0
    plugin.query.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_datapoints_have_no_history(plugin):
    assert await read("today", identifier="invalid") is None
    assert await read("today", identifier="00000000-0000-0000-0000-000000000000") is None


def test_narrow_bars_are_merged_by_weighted_average():
    data = history([(0, 0), (3600, 4), (7200, 6), (24 * 3600, 8)], width=3600)
    assert [value for _, _, value in bars(data, 24)] == [0, 4, 6, 8]
    merged = bars(data, 12)
    assert [value for _, _, value in merged] == [2, 6, 8]
    assert merged[0][:2] == (data.start, data.start + 7200) and merged[-1][1] == data.end
    weighted = History(((data.start, 1, 3), (data.start, 5, 1)), data.start, data.end, bar_seconds=3600, bar_origin=data.start - 1800)
    assert bars(weighted, 100) == [(data.start, data.start + 1800, 2)]


@pytest.mark.parametrize(
    ("low", "high", "maximum", "ticks", "decimals"),
    [
        (18.2, 23.9, 5, [18, 20, 22, 24], 0),
        (0, 1, 6, [0, 0.2, 0.4, 0.6, 0.8, 1], 1),
        (-800, 800, 3, [-1000, 0, 1000], 0),
        (20, 20, 2, [15, 20, 25], 0),
        (0, 0, 2, [-2, 0, 2], 0),
    ],
)
def test_value_axis_uses_round_steps_around_the_data(low, high, maximum, ticks, decimals):
    result, places = value_ticks(low, high, maximum)
    assert result == pytest.approx(ticks) and places == decimals
    assert result[0] <= low and result[-1] >= high


@pytest.mark.parametrize(
    ("hours", "region", "maximum", "labels"),
    [
        (3, "de-CH", 4, ["22:00", "23:00", "15.07."]),
        (72, "en-US", 4, ["07/13", "07/14", "07/15"]),
        (72, "fr-FR", 2, ["14/07"]),
        (24 * 14, "fr-CH", 2, ["06.07.", "13.07."]),
        (24 * 90, "de-DE", 0, ["27.04.", "25.05.", "22.06."]),
    ],
)
def test_time_axis_uses_round_local_times(hours, region, maximum, labels):
    result = time_ticks(history([], hours=hours, region=region), maximum)
    assert [label for _, label in result] == labels


@pytest.mark.parametrize(
    ("end", "zone", "maximum", "labels"),
    [
        # Clocks go forward from 02:00 to 03:00, and back from 03:00 to 02:00.
        (datetime(2026, 3, 29, 2, tzinfo=UTC), "Europe/Zurich", 6, ["29.03.", "00:30", "01:00", "01:30", "03:00", "03:30", "04:00"]),
        (datetime(2026, 10, 25, 2, tzinfo=UTC), "Europe/Zurich", 3, ["01:00", "02:00", "02:00", "03:00"]),
        # In Havana, midnight itself is skipped.
        (datetime(2026, 3, 8, 7, tzinfo=UTC), "America/Havana", 3, ["23:00", "08.03.", "02:00", "03:00"]),
    ],
)
def test_time_axis_follows_clock_changes(end, zone, maximum, labels):
    data = History((), end.timestamp() - 3 * 3600, end.timestamp(), zone=ZoneInfo(zone))
    ticks = time_ticks(data, maximum)
    assert [label for _, label in ticks] == labels
    moments = [moment for moment, _ in ticks]
    assert moments == sorted(set(moments))


def test_only_one_series_is_requested():
    def request(kind, config, datapoint=None):
        return history_request(WidgetInstance(type=kind, config=config, datapoint_id=datapoint))

    extra = {"series": [None, {}, {"dp_id": "second"}, {"dp_id": "third"}], "time_range": "today", "chart_type": "bar"}
    assert request("Chart", extra, "first") == HistoryRequest("first", "today", True)
    assert request("Chart", extra) == HistoryRequest("second", "today", True)
    assert request("Chart", {"series": "invalid"}) is None
    assert request("Chart", {}, "first") == HistoryRequest("first", "last_7d")
    assert request("ValueDisplay", {"mode": "history", "history_time_range": "last_1h"}, "first") == HistoryRequest("first", "last_1h")
    assert request("ValueDisplay", {"mode": "value"}, "first") is None
    assert request("Info", {}, "first") is None


def card(kind, config, data=None, value=20.0):
    widget = WidgetInstance(type=kind, config=config, datapoint_id="dp")
    return widget_card(widget, {"dp": Reading(value, "°C")}, None, "de-CH", "de", history=data)


def test_chart_and_value_history_cards():
    data = history([(0, 1)], unit="°C")
    assert card("Chart", {"label": "Bad"}, data) == Card("Bad (°C)", chart=data)
    assert card("Chart", {}, data).title == "°C"
    assert card("Chart", {"label": "Bad"}, history([(0, 1)])).title == "Bad"
    for missing in (None, history([])):
        assert card("Chart", {"label": "Bad"}, missing) == Card("Bad", lines=("Keine Verlaufsdaten",))
        assert card("ValueDisplay", {"mode": "history"}, missing) == Card("", "20.0 °C")
    assert card("ValueDisplay", {"mode": "history", "secondary_dp_id": "dp"}, data) == Card("", "20.0 °C", chart=data)


@pytest.mark.parametrize(
    ("config", "value", "expected"),
    [
        ({"mode": "gauge_arc"}, 20.0, ValueGauge("20.0", "°C", "0", "100", 0.2)),
        ({"mode": "gauge_circle", "gauge_min": 10, "gauge_max": 30.5}, 99.0, ValueGauge("99.0", "°C", "10", "30.5", 1, True)),
        ({"mode": "gauge_arc", "gauge_min": 5, "gauge_max": 5}, 20.0, ValueGauge("20.0", "°C", "5", "5", 0)),
        ({"mode": "gauge_arc", "gauge_min": 5}, None, ValueGauge("—", "", "5", "100", 0)),
    ],
)
def test_gauge_values_stay_within_the_scale(config, value, expected):
    assert card("ValueDisplay", config, value=value).gauge == expected


def draw(content, size=(300, 200), scale=1.0):
    from PIL import Image, ImageDraw

    from obs.eink_render import _draw_card

    texts = []

    class Recorder:
        def __init__(self, target):
            self.target = target

        def __getattr__(self, name):
            return getattr(self.target, name)

        def text(self, position, text, **options):
            left, _, right, _ = self.target.textbbox(position, text, font=options["font"], anchor=options["anchor"])
            texts.append((text, left, right, options["font"].getname()[1]))
            self.target.text(position, text, **options)

    canvas = Image.new("L", size, color=255)
    _draw_card(canvas, Recorder(ImageDraw.Draw(canvas)), (0, 0, size[0] - 1, size[1] - 1), content, scale, False)
    return canvas, texts


def black(canvas, box=None):
    area = canvas.crop(box) if box else canvas
    return area.histogram()[0]


@pytest.mark.parametrize("circle", [False, True])
def test_gauge_fills_with_its_value(circle):
    amounts = []
    for fraction in (0, 0.001, 0.25, 0.5, 0.75, 0.999, 1):
        canvas, texts = draw(Card("CO2", "x", gauge=ValueGauge("612", "ppm", "0", "2'000", fraction, circle)))
        amounts.append(black(canvas))
        assert {"CO2", "612", "ppm"} <= {text for text, *_ in texts}
        assert ("2'000" in {text for text, *_ in texts}) is not circle
    assert amounts == sorted(amounts) and amounts[1] - amounts[0] < 50 and amounts[-1] - amounts[-2] < 200
    assert amounts[2] < amounts[3] < amounts[4] < amounts[5]


def test_gauge_shrinks_long_texts_and_falls_back_without_room():
    for size in ((120, 100), (260, 160)):
        _, texts = draw(Card(gauge=ValueGauge("1'234'567.89", "Kilowattstunden", "-10'000'000", "10'000'000", 0.5)), size)
        _, minimum, maximum, unit = texts
        # Side by side within the card, whatever has to be cut.
        spans = [minimum, *([unit] if unit[0] else []), maximum]
        assert spans[0][1] >= 0 and spans[-1][2] <= size[0]
        assert all(before[2] <= after[1] for before, after in pairwise(spans))
    assert unit[0].startswith("K")
    draw(Card(gauge=ValueGauge("5", "", "0", "10", 0.5, True)))
    _, texts = draw(Card("CO2", "612 ppm", gauge=ValueGauge("612", "ppm", "0", "9", 0.5)), (200, 70))
    assert [text for text, *_ in texts] == ["CO2", "612 ppm"]


def test_line_chart_has_labelled_axes():
    data = history([(0, 18), (43200, 24), (86400, 20)], region="de-CH")
    canvas, texts = draw(Card("Bad", chart=data), (400, 200))
    labels = [text for text, *_ in texts]
    assert labels[0] == "Bad" and {"18", "24", "15.07.", "12:00"} <= set(labels)
    assert all(left >= 0 and right <= 400 for _, left, right, _ in texts)
    assert black(canvas) > 500


def test_time_labels_never_overlap():
    data = history([(0, 1), (3 * 3600, 2)], hours=3, end=NOW.timestamp() - 1800, start=NOW.timestamp() - 3.5 * 3600)
    amounts = set()
    for width in range(120, 400, 7):
        _, texts = draw(Card(chart=data), (width, 120))
        labels = [entry for entry in texts if ":" in entry[0] or entry[0].endswith(".")]
        amounts.add(len(labels))
        assert labels[-1][2] <= width
        assert all(before[2] <= after[1] for before, after in pairwise(labels))
    assert len(amounts) > 1


def test_bars_start_at_zero():
    data = history([(0, 5), (43200, -5)], width=43200)
    canvas, texts = draw(Card("", chart=data), (400, 200))
    assert "0" in {text for text, *_ in texts}
    middle = 95
    left, right = (100, 180), (260, 380)
    assert black(canvas, (left[0], 20, left[1], middle - 15)) > 10 * black(canvas, (left[0], middle + 15, left[1], 170))
    assert black(canvas, (right[0], middle + 15, right[1], 150)) > 10 * black(canvas, (right[0], 25, right[1], middle - 15))


def test_charts_adapt_to_the_available_space():
    steady = history([(0, 7), (86400, 7)])
    for data in (steady, history([(43200, 7)]), history([(0, 1), (86400, 9)])):
        canvas, texts = draw(Card("Bad", "7 °C", chart=data), (200, 140))
        assert [text for text, *_ in texts] == ["Bad", "7 °C"]
        assert black(canvas, (0, 60, 200, 140)) > 50
    # Too low for a chart, or too low for its axes.
    canvas, _ = draw(Card("Bad", "7 °C", chart=steady), (200, 60))
    assert black(canvas, (0, 52, 200, 60)) == 0
    assert [text for text, *_ in draw(Card("Bad", chart=steady), (200, 70))[1]] == ["Bad"]
    # Values that are too wide leave the room to the chart.
    _, texts = draw(Card(chart=history([(0, 1e12), (86400, 9e12)])), (150, 120))
    assert texts and not any("000" in text for text, *_ in texts)


def test_small_text_is_bold_unless_that_would_cut_it():
    lines = Card("Bad", "7", ("Luftfeuchte 45.3 %",))
    assert [weight for *_, weight in draw(lines)[1]] == ["Bold"] * 3
    from obs.eink_render import _body_font, _fit

    font = _body_font(12)
    text, chosen = _fit("Luftfeuchte 45.3 %", font, int(font.getlength("Luftfeuchte 45.3 %")) - 2)
    assert text == "Luftfeuchte 45.3 %" and chosen.getname()[1] == "Book"
    assert _fit("Luftfeuchte 45.3 %", font, 40)[0].endswith("…")
    assert _body_font(24).getname()[1] == "Book"


@pytest.mark.asyncio
async def test_page_shares_one_query_and_survives_a_history_outage(monkeypatch):
    from obs.eink_render import DisplayRenderer
    from obs.models.visu import PageConfig

    calls = []

    async def fetch(request, *_args):
        calls.append(request.datapoint_id)
        if request.datapoint_id == "broken":
            raise RuntimeError("History plugin not initialized")
        if request.datapoint_id == "slow":
            await asyncio.sleep(10)
        return history([(0, 1), (3600, 2)])

    monkeypatch.setattr("obs.eink_render.read_history", fetch)
    monkeypatch.setattr("obs.eink_render._HISTORY_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr("obs.eink_render.get_registry", Mock)
    page = PageConfig(widgets=[WidgetInstance(type="Chart", datapoint_id=name) for name in ("good", "good", "broken", "slow")])
    cards = await DisplayRenderer()._read_cards(Mock(fetchall=AsyncMock(return_value=[])), page)
    assert calls == ["good", "broken", "slow"]
    assert [content.chart is not None for _, content in cards] == [True, True, False, False]
