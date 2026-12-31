"""Cover e-ink layout, device formats and cached rendering without a browser."""

import asyncio
import io
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from obs.eink import Display, DisplaySettings
from obs.eink_render import DisplayRenderer, RenderedImage, _WeatherEntry, draw_page
from obs.eink_widgets import AgendaDay, Card, ForecastDay, ThermostatGauge
from obs.models.visu import PageConfig, WidgetInstance


def display(**overrides):
    return Display(**({"name": " Flur ", "mac": "02:11:22:33:44:55", "page_id": uuid4()} | overrides))


@pytest.mark.parametrize("url", ["http://office.test/path", "https://user@office.test", "http://office.test/?q=x", "http://office.test/#part"])
def test_server_address_is_an_origin(url):
    with pytest.raises(ValidationError, match="Use an HTTP origin"):
        DisplaySettings(base_url=url)


def test_profiles_require_a_server_and_unique_devices():
    device = display()
    assert device.name == "Flur"
    assert device.viewport() == (800, 480)
    with pytest.raises(ValidationError, match="OBS server address"):
        DisplaySettings(devices=[device])
    with pytest.raises(ValidationError, match="MAC addresses must be unique"):
        DisplaySettings(base_url="http://office.test", devices=[device, device])


def test_render_portrait_png_with_weather_agenda_and_thermostat():
    image_module = pytest.importorskip("PIL.Image")
    weather = WidgetInstance(type="Wetter", x=0, y=0, w=6, h=4)
    thermostat = WidgetInstance(type="RTR", x=6, y=0, w=6, h=4)
    agenda = WidgetInstance(type="Terminliste", x=0, y=4, w=6, h=3)
    text = WidgetInstance(type="Text", x=6, y=4, w=6, h=3)
    invalid = WidgetInstance(type="Text", x=-1)
    page = PageConfig(widgets=[weather, thermostat, agenda, text, invalid])
    cards = [
        (
            weather,
            Card(
                "Wetter",
                "5°C",
                ("Bewölkt", "Wind 1 m/s"),
                weather_icon="cloud",
                forecast=(ForecastDay("Do", "snow", "6°C", "1°C", "100 %"), ForecastDay("Fr", "rain", "5°C", "1°C")),
                attribution="Open-Meteo.com",
            ),
        ),
        (thermostat, Card("Bad", thermostat=ThermostatGauge("23,0", "21,2 °C", "°C Soll", "Ist", "18°", "25°", 0.7, 0.45, "Komfort"))),
        (
            agenda,
            Card(
                "Termine",
                agenda=(
                    AgendaDay("Heute", ("Ein längerer Kalendertext mit mehreren Wörtern", "Bioabfälle"), True),
                    AgendaDay("Morgen", ("Restmüll",)),
                ),
            ),
        ),
        (text, Card(text="Ein längerer Text mit mehreren Wörtern und einem Eintrag\nin der nächsten Zeile", align="right")),
        (invalid, Card(text="Must not appear")),
    ]
    profile = display(width=600, height=800, aspect_ratio="4:3")
    result = draw_page(profile, page, cards)
    assert result.media_type == "image/png"
    with image_module.open(io.BytesIO(result.data)) as image:
        assert image.mode == "1" and image.size == (600, 800)
        assert image.crop((0, 0, 600, 174)).getextrema() == (255, 255)
        for bounds in [(0, 175, 300, 400), (300, 175, 600, 400), (0, 400, 300, 620), (300, 400, 600, 620)]:
            assert image.crop(bounds).getextrema() == (0, 255)
    # Small tiles must still produce a valid image when a gauge or forecast cannot fit.
    result = draw_page(display(width=64, height=64), page, cards)
    with image_module.open(io.BytesIO(result.data)) as image:
        assert image.size == (64, 64)


@pytest.mark.asyncio
async def test_renderer_deduplicates_requests_and_invalidates_removed_devices(monkeypatch):
    render = DisplayRenderer()
    device = display()
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def capture(entry):
        calls.append(entry.config)
        entered.set()
        await release.wait()
        entry.image = RenderedImage(b"ready", "image/bmp")
        entry.created_at = 12
        entry.due = float("inf")
        entry.task = None

    monkeypatch.setattr(render, "_render", capture)
    assert render.get(device, refresh=True) == (None, 0)
    await entered.wait()
    assert render.get(device, refresh=True) == (None, 0)
    release.set()
    await asyncio.sleep(0)
    assert render.get(device, refresh=True) == (RenderedImage(b"ready", "image/bmp"), 12)
    assert calls == [device]
    render.discard_unconfigured([device])
    assert render.get(device, refresh=False)[0] is not None
    render.discard_unconfigured([])
    assert render.get(device, refresh=False)[0] is None
    release.clear()
    render.get(device, refresh=True)
    await asyncio.sleep(0)
    await render.close()
    assert not render._entries


@pytest.mark.asyncio
async def test_weather_cache_preserves_last_good_payload_on_provider_failure(monkeypatch):
    render = DisplayRenderer()
    url = "https://weather.example.test/"
    now = 100.0
    calls = []

    async def weather(source):
        calls.append(source)
        if len(calls) > 1:
            raise HTTPException(502)
        return {"temperature": 15}

    monkeypatch.setattr("obs.eink_render.time.monotonic", lambda: now)
    monkeypatch.setattr("obs.api.v1.weather.fetch_weather_data", weather)
    assert await render._weather_data(url, 60) == {"temperature": 15}
    assert await render._weather_data(url, 60) == {"temperature": 15}
    assert calls == [url]
    now += 61
    assert await render._weather_data(url, 60) == {"temperature": 15}
    assert await render._weather_data(url + "other", 60) is None
    await render.close()


def test_bundled_fonts_cover_the_supported_languages():
    from obs.eink_render import _FONT_DIR, _font

    def bitmap(font, character):
        mask = font.getmask(character)
        return mask.size, bytes(mask)

    for bold in (False, True):
        font = _font(20, bold)
        assert font.path == _FONT_DIR / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
        missing = bitmap(font, "\U000f0000")
        assert not [character for character in "äöüÄÖÜßéèêçàùòìñíáó°—…•·'" if bitmap(font, character) == missing]


@pytest.mark.asyncio
async def test_renderer_discard_cancels_an_in_flight_render(monkeypatch):
    render = DisplayRenderer()
    device = display()
    waiting = asyncio.Event()

    async def blocked(_entry):
        await waiting.wait()

    monkeypatch.setattr(render, "_render", blocked)
    render.get(device, refresh=True)
    task = render._entries[device.mac].task
    await asyncio.sleep(0)
    render.discard_unconfigured([])
    with pytest.raises(asyncio.CancelledError):
        await task
    assert render.get(device, refresh=False) == (None, 0)


@pytest.mark.asyncio
async def test_renderer_handles_deleted_restricted_or_unreadable_pages(monkeypatch):
    from unittest.mock import AsyncMock

    renderer = DisplayRenderer()
    device = display()
    renderer.get(device, refresh=False)
    entry = renderer._entries[device.mac]
    store = AsyncMock()
    available = AsyncMock(return_value=False)
    monkeypatch.setattr("obs.eink_render.get_db", lambda: store)
    monkeypatch.setattr("obs.eink_render.page_is_renderable", available)
    await renderer._render(entry)
    store.fetchone.assert_not_awaited()
    available.return_value = True
    store.fetchone.return_value = None
    await renderer._render(entry)
    assert entry.image is None
    store.fetchone.return_value = {"page_config": "invalid"}
    await renderer._render(entry)
    assert entry.due > 0 and entry.task is None


def test_page_reader_uses_extra_and_secondary_datapoint_ids(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from obs.eink_render import _read_data

    keys = list(map(str, (uuid4(), uuid4())))
    point = SimpleNamespace(unit="°C")
    registry = Mock(get=Mock(return_value=point))
    registry.get_value.side_effect = [SimpleNamespace(value=20, quality="good"), SimpleNamespace(value=99, quality="bad")]
    monkeypatch.setattr("obs.eink_render.get_registry", lambda: registry)
    widgets = [
        WidgetInstance(type="ValueDisplay", config={"secondary_dp_id": keys[0]}),
        WidgetInstance(type="Info", config={"extra_datapoints": [None, {"id": keys[1]}, {"id": "invalid"}]}),
    ]
    readings = _read_data(widgets)
    assert len(readings) == 1 and next(iter(readings.values())).value == 20


def test_saved_settings_accept_explicitly_empty_address():
    assert DisplaySettings(base_url="").base_url is None


def test_tight_cards_render_when_labels_cannot_fit():
    from obs.eink_render import _draw_card, _draw_thermostat

    image_module = pytest.importorskip("PIL.Image")
    draw_module = pytest.importorskip("PIL.ImageDraw")
    canvas = image_module.new("L", (100, 100), color=255)
    draw = draw_module.Draw(canvas)
    assert not _draw_thermostat(draw, (0, 0, 100, 100), Card(), 1)
    _draw_card(canvas, draw, (0, 0, 6, 6), Card("Small"), 1, True)
    day = AgendaDay("Heute", ("first", "second"))
    _draw_card(canvas, draw, (0, 0, 100, 25), Card(agenda=(day,)), 0.5, True)
    far = WidgetInstance(type="Text", x=10000, y=10000)
    near = WidgetInstance(type="Text", x=0, y=0)
    path = draw_page(display(), PageConfig(widgets=[far, near]), [(near, Card(text="Small"))])
    with image_module.open(io.BytesIO(path.data)) as image:
        assert image.getextrema() == (255, 255)


@pytest.mark.asyncio
async def test_weather_cache_bounds_its_entries(monkeypatch):
    from unittest.mock import AsyncMock

    fetch = AsyncMock(return_value={"temperature": 15})
    monkeypatch.setattr("obs.api.v1.weather.fetch_weather_data", fetch)
    renderer = DisplayRenderer()
    for index in range(129):
        await renderer._weather_data(f"https://example.test/{index}", 60)
    assert len(renderer._weather) == 128
    assert "https://example.test/0" not in renderer._weather
    await renderer.close()


def test_monochrome_widgets_draw_with_optional_content_missing():
    image_module = pytest.importorskip("PIL.Image")
    draw_module = pytest.importorskip("PIL.ImageDraw")
    from obs.eink_render import _datapoints, _draw_card, _draw_thermostat, _draw_weather_card

    assert tuple(_datapoints(WidgetInstance(type="RTR"))) == ()
    canvas = image_module.new("L", (200, 200), color=255)
    draw = draw_module.Draw(canvas)
    _draw_weather_card(canvas, draw, (0, 0, 100, 100), Card(value="5°C", weather_icon="cloud"), 1)
    _draw_card(canvas, draw, (0, 0, 100, 100), Card(lines=("No events",)), 1, True)
    gauge = ThermostatGauge("—", "—", "Target", "Actual", "18°", "25°", None, None)
    assert _draw_thermostat(draw, (0, 0, 100, 100), Card(thermostat=gauge), 1)
    gauge = ThermostatGauge("18", "—", "Target", "Actual", "18°", "25°", 0, None, "Off")
    assert _draw_thermostat(draw, (0, 0, 100, 120), Card(thermostat=gauge), 2)
    # A large font inside a short, narrow dial leaves no room for the actual value.
    assert _draw_thermostat(draw, (0, 0, 60, 180), Card(thermostat=gauge), 4)
    assert canvas.getextrema() == (0, 255)


@pytest.mark.asyncio
async def test_renderer_does_not_change_version_for_identical_frames(monkeypatch):
    from unittest.mock import AsyncMock

    renderer = DisplayRenderer()
    device = display()
    renderer.get(device, refresh=False)
    entry = renderer._entries[device.mac]
    store = AsyncMock()
    store.fetchone.return_value = {"page_config": None}
    image = RenderedImage(b"stable", "image/bmp")
    entry.image, entry.created_at = image, 123
    monkeypatch.setattr("obs.eink_render.get_db", lambda: store)
    monkeypatch.setattr("obs.eink_render.page_is_renderable", AsyncMock(return_value=True))
    monkeypatch.setattr(renderer, "_read_cards", AsyncMock(return_value=[]))
    monkeypatch.setattr("obs.eink_render.draw_page", lambda *_args: image)
    await renderer._render(entry)
    assert renderer.get(device, refresh=False) == (image, 123)


class _Recorder:
    """Collect drawn texts while still drawing them, so Pillow's own checks apply."""

    def __init__(self, draw):
        self._draw = draw
        self.texts = []

    def __getattr__(self, name):
        return getattr(self._draw, name)

    def text(self, position, text, **options):
        self.texts.append((text, options["font"].size, position[1]))
        self._draw.text(position, text, **options)


def _drawn(card, size, scale):
    from PIL import Image, ImageDraw

    from obs.eink_render import _draw_card

    canvas = Image.new("L", size, color=255)
    recorder = _Recorder(ImageDraw.Draw(canvas))
    _draw_card(canvas, recorder, (0, 0, size[0] - 1, size[1] - 1), card, scale, True)
    return recorder.texts


@pytest.mark.parametrize(
    "card",
    [
        Card("Ti\ntel", "a\r\nb", ("c\u2028d",)),
        Card("Ti\ntel", "5°C", ("a\nb",), weather_icon="sun"),
        Card("Ti\ntel", thermostat=ThermostatGauge("20\n1", "21", "°C\nSoll", "Ist", "5°", "35°", 0.5, 0.5, "Auto\nx")),
        Card("Ti\ntel", agenda=(AgendaDay("Mo\n11.", ("a\nb",)),)),
    ],
)
def test_line_breaks_in_values_do_not_stop_the_page(card):
    texts = [text for text, _, _ in _drawn(card, (300, 200), 1)]
    assert "Ti tel" in texts
    assert not any("\n" in text for text in texts)


def test_short_cards_keep_the_value_next_to_its_label():
    card = Card("Titel", "21.5 °C")
    roomy = _drawn(card, (200, 100), 1)
    assert [(text, size) for text, size, _ in roomy] == [("Titel", 14), ("21.5 °C", 28)]
    # The value shrinks as long as it stays at least as large as the title.
    shrunk = _drawn(card, (200, 58), 1)
    assert [text for text, _, _ in shrunk] == ["Titel", "21.5 °C"]
    assert 14 <= shrunk[1][1] < 28 and shrunk[1][2] > shrunk[0][2]
    title, value = _drawn(card, (200, 40), 1)
    assert (title[0], value[0]) == ("Titel", "21.5 °C") and title[2] == value[2]
    # Without space beside the value, only the label is cut.
    title, value = _drawn(Card("Wohnzimmer", "21.5 °C"), (100, 34), 1)
    assert title[0] != "Wohnzimmer" and value[0] == "21.5 °C"
    assert [text for text, _, _ in _drawn(Card(value="21.5 °C"), (200, 40), 1)] == ["21.5 °C"]
    assert _drawn(card, (200, 20), 1) == []


@pytest.mark.parametrize("rows", [14, 16, 20])
def test_value_stays_visible_on_tall_pages(rows, monkeypatch):
    from PIL import ImageDraw

    widgets = [WidgetInstance(type="ValueDisplay", x=0, y=y, w=6, h=1) for y in range(rows)]
    recorders = []
    real_draw = ImageDraw.Draw

    def record(canvas):
        recorders.append(_Recorder(real_draw(canvas)))
        return recorders[-1]

    monkeypatch.setattr(ImageDraw, "Draw", record)
    draw_page(display(), PageConfig(widgets=widgets), [(widgets[0], Card("Titel", "21.5 °C"))])
    assert [text for text, _, _ in recorders[0].texts] == ["Titel", "21.5 °C"]


def test_short_weather_and_agenda_cards_drop_the_title_first():
    weather = Card("Zürich", "5°C", weather_icon="sun")
    assert [text for text, _, _ in _drawn(weather, (200, 100), 1)] == ["Zürich", "5°C"]
    assert [text for text, _, _ in _drawn(weather, (200, 48), 1)] == ["5°C"]
    agenda = Card("Termine", agenda=(AgendaDay("Heute", ("Restmüll",), True),))
    assert [text for text, _, _ in _drawn(agenda, (300, 100), 1)] == ["Termine", "Heute", "Restmüll"]
    assert [text for text, _, _ in _drawn(agenda, (300, 40), 1)] == ["Heute", "Restmüll"]


@pytest.mark.asyncio
async def test_unresponsive_weather_provider_keeps_the_last_forecast(monkeypatch):
    renderer = DisplayRenderer()
    url = "https://weather.example.test/"
    calls = []

    async def weather(_url):
        calls.append(_url)
        if len(calls) > 1:
            await asyncio.Event().wait()
        return {"temperature": 15}

    monkeypatch.setattr("obs.eink_render._WEATHER_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr("obs.api.v1.weather.fetch_weather_data", weather)
    assert await renderer._weather_data(url, 60) == {"temperature": 15}
    # Expire the entry instead of patching the clock, which the timeout itself needs.
    renderer._weather[url] = _WeatherEntry(0, {"temperature": 15})
    assert await renderer._weather_data(url, 60) == {"temperature": 15}
    # The failure is remembered, so the next render does not wait for the provider again.
    assert await renderer._weather_data(url, 60) == {"temperature": 15}
    assert len(calls) == 2


def _prepare_renderer(monkeypatch, language="de"):
    from unittest.mock import AsyncMock

    store = AsyncMock()

    async def fetchone(query, *_args):
        if "visu_nodes" in query:
            return {"page_config": None}
        return {"value": language} if language else None

    store.fetchone.side_effect = fetchone
    monkeypatch.setattr("obs.eink_render.get_db", lambda: store)
    monkeypatch.setattr("obs.eink_render.page_is_renderable", AsyncMock(return_value=True))
    renderer = DisplayRenderer()
    monkeypatch.setattr(renderer, "_read_cards", AsyncMock(return_value=[]))
    return renderer


@pytest.mark.asyncio
async def test_every_poll_receives_the_current_frame(monkeypatch):
    renderer = _prepare_renderer(monkeypatch)
    device = display(refresh_rate=86400)
    now = 1000.0
    images = []

    def draw(*_args):
        images.append(RenderedImage(f"frame {len(images)}".encode(), "image/bmp"))
        return images[-1]

    monkeypatch.setattr("obs.eink_render.time.monotonic", lambda: now)
    monkeypatch.setattr("obs.eink_render.draw_page", draw)
    first = await renderer.frame(device)
    assert first.image.data == b"frame 0" and first.refresh_rate == 86400
    # A repeated request right away shares the frame.
    assert (await renderer.frame(device)).image is first.image
    # A device waking slightly early must still not be handed yesterday's page.
    now += 86390
    second = await renderer.frame(device)
    assert second.image.data == b"frame 1"
    assert renderer.announced(device) is second.image
    await renderer.close()


@pytest.mark.asyncio
async def test_notice_replaces_a_page_that_is_not_ready(monkeypatch):
    renderer = _prepare_renderer(monkeypatch, language=None)
    device = display(refresh_rate=600)
    release = asyncio.Event()
    messages = []
    finished = RenderedImage(b"finished", "image/bmp")

    async def slow_cards(*_args):
        await release.wait()
        return []

    def notice(_device, message):
        messages.append(message)
        return RenderedImage(b"notice", "image/bmp")

    monkeypatch.setattr(renderer, "_read_cards", slow_cards)
    monkeypatch.setattr("obs.eink_render.FRAME_WAIT_SECONDS", 0.01)
    monkeypatch.setattr("obs.eink_render.draw_notice", notice)
    monkeypatch.setattr("obs.eink_render.draw_page", lambda *_args: finished)
    assert renderer.announced(device) is None
    frame = await renderer.frame(device)
    assert (frame.image.data, frame.created_at, frame.refresh_rate) == (b"notice", 0, 60)
    assert "wird vorbereitet" in messages[0]
    task = renderer._entries[device.mac].task
    release.set()
    await task
    # The firmware caches by file name: the download has to match what was announced.
    assert renderer.announced(device) is frame.image
    assert (await renderer.frame(device)).image is finished
    assert renderer.announced(device) is finished
    await renderer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("refresh_rate", "expected"), [(120, 120), (3600, 300)])
async def test_notice_reports_a_failed_page_until_it_recovers(monkeypatch, refresh_rate, expected):
    renderer = _prepare_renderer(monkeypatch, language="fr")
    device = display(refresh_rate=refresh_rate)
    messages = []
    now = 1000.0

    def broken(*_args):
        raise RuntimeError("broken page")

    def notice(_device, message):
        messages.append(message)
        return RenderedImage(b"notice", "image/bmp")

    monkeypatch.setattr("obs.eink_render.time.monotonic", lambda: now)
    monkeypatch.setattr("obs.eink_render.draw_notice", notice)
    monkeypatch.setattr("obs.eink_render.draw_page", broken)
    frame = await renderer.frame(device)
    assert frame.refresh_rate == expected
    assert "journal OBS" in messages[0]
    finished = RenderedImage(b"finished", "image/bmp")
    monkeypatch.setattr("obs.eink_render.draw_page", lambda *_args: finished)
    now += 31
    assert (await renderer.frame(device)).image is finished
    assert not renderer._entries[device.mac].failed
    await renderer.close()


@pytest.mark.parametrize(("width", "height", "media_type"), [(800, 480, "image/bmp"), (64, 64, "image/png"), (1404, 1872, "image/png")])
def test_notice_fits_every_panel(width, height, media_type):
    from PIL import Image

    from obs.eink_i18n import label
    from obs.eink_render import draw_notice

    notice = draw_notice(display(width=width, height=height), label("page_failed", "de"))
    assert notice.media_type == media_type
    with Image.open(io.BytesIO(notice.data)) as image:
        assert image.size == (width, height) and image.getextrema() == (0, 255)


def test_cards_without_room_leave_out_what_does_not_fit():
    from obs.eink_render import _draw_weather_card

    assert _drawn(Card("Zürich", "5°C", weather_icon="sun"), (200, 40), 1) == []
    assert _drawn(Card("Zürich", "5°C", weather_icon="sun"), (200, 18), 1) == []
    from PIL import Image, ImageDraw

    canvas = Image.new("L", (100, 60), color=255)
    _draw_weather_card(canvas, ImageDraw.Draw(canvas), (0, 0, 9, 60), Card(value="5°C", weather_icon="sun"), 1)
    days = (AgendaDay("Heute", ("Restmüll",), True), AgendaDay("Morgen", ("Papier",)))
    assert [text for text, _, _ in _drawn(Card(agenda=days), (300, 40), 1)] == ["Heute", "Restmüll"]
