"""Render a Visu page directly to a monochrome e-ink image and cache it."""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from functools import lru_cache
from math import cos, degrees, radians, sin
from pathlib import Path
from uuid import UUID

from obs.core.registry import get_registry
from obs.db.database import Database, get_db
from obs.eink import Display, page_is_renderable
from obs.eink_history import History, HistoryRequest, bars, read_history, time_ticks, value_ticks
from obs.eink_i18n import label as translate
from obs.eink_weather_icons import weather_symbol
from obs.eink_widgets import SUPPORTED_WIDGETS, Card, Reading, ValueGauge, calendar_sources, count, history_request, timezone_or_utc, widget_card
from obs.models.visu import PageConfig, WidgetInstance
from obs.regional_format import format_number, resolve_region_format

logger = logging.getLogger(__name__)

# Shipped with OBS: the host may have no fonts at all, and Pillow's built-in one lacks umlauts.
_FONT_DIR = Path(__file__).parent / "assets" / "fonts"
_LINE_BREAKS = re.compile(r"[\t\n\r\v\f\x1c-\x1e\x85\u2028\u2029]+")

# The firmware gives up on /api/display after 15 s. A weather provider gets less than the
# time a request waits, so an unreachable one does not cost the page its current values.
FRAME_WAIT_SECONDS = 8.0
_WEATHER_TIMEOUT_SECONDS = 6.0
_HISTORY_TIMEOUT_SECONDS = 6.0
# Every poll shows current values; only repeated requests in quick succession share a frame.
_MIN_RENDER_INTERVAL = 30
# Pixel size from which the strokes of the regular font are wide enough.
_REGULAR_FROM = 24


@dataclass(frozen=True)
class RenderedImage:
    data: bytes
    media_type: str


def _datapoints(widget: WidgetInstance) -> Iterator[str]:
    if widget.type == "Terminliste":
        yield from calendar_sources(widget)
        return
    if widget.type not in {"ValueDisplay", "Info", "RTR"}:
        return
    if widget.datapoint_id:
        yield widget.datapoint_id
    if widget.type == "ValueDisplay":
        secondary = widget.config.get("secondary_dp_id")
        if isinstance(secondary, str):
            yield secondary
    elif widget.type == "RTR":
        for identifier in (widget.status_datapoint_id, widget.config.get("actual_temp_dp_id"), widget.config.get("mode_dp_id")):
            if isinstance(identifier, str) and identifier:
                yield identifier
    else:
        extras = widget.config.get("extra_datapoints")
        if isinstance(extras, list):
            for extra in extras:
                if isinstance(extra, dict) and isinstance(extra.get("id"), str):
                    yield extra["id"]


def _read_data(widgets: list[WidgetInstance]) -> dict[str, Reading]:
    registry = get_registry()
    readings = {}
    for identifier in {identifier for widget in widgets for identifier in _datapoints(widget)}:
        try:
            key = UUID(identifier)
        except ValueError:
            continue
        datapoint = registry.get(key)
        state = registry.get_value(key)
        if datapoint is not None and state is not None and state.quality in {"good", "uncertain"}:
            readings[identifier] = Reading(state.value, datapoint.unit or "")
    return readings


@lru_cache(maxsize=128)
def _font(size: int, bold: bool = False):
    from PIL import ImageFont

    return ImageFont.truetype(_FONT_DIR / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), size)


def _body_font(size: int):
    """Small text needs the bold cut: strokes of the regular one are a single, barely legible pixel."""
    return _font(size, size < _REGULAR_FROM)


def _fit(text: str, font, width: int):
    """Return *text* and the font to draw it with, giving up the bold cut before any text."""
    text = _single_line(text)
    if font.getlength(text) > width:
        font = _font(font.size)
    return _ellipsize(text, font, width), font


def _line_height(size: int) -> int:
    return max(10, round(size * 1.25))


def _single_line(text: str) -> str:
    """Pillow cannot measure or anchor text that contains line breaks."""
    return _LINE_BREAKS.sub(" ", text)


def _ellipsize(text: str, font, width: int) -> str:
    text = _single_line(text)
    if font.getlength(text) <= width:
        return text
    left, right = 0, len(text)
    while left < right:
        middle = (left + right + 1) // 2
        if font.getlength(text[:middle] + "…") <= width:
            left = middle
        else:
            right = middle - 1
    return text[:left].rstrip() + "…" if width >= font.getlength("…") else ""


def _wrap(text: str, font, width: int) -> Iterator[str]:
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}".strip()
            if line and font.getlength(candidate) > width:
                yield line
                line = ""
            line = f"{line} {word}".strip()
        yield line


def _draw_weather_card(canvas, draw, bounds: tuple[int, int, int, int], card: Card, scale: float) -> None:
    left, top, right, bottom = bounds
    width = right - left
    height = bottom - top
    heading_font = _font(max(8, round(14 * scale)), True)
    value_font = _font(max(10, round(28 * scale)), True)
    detail_font = _body_font(max(8, round(13 * scale)))
    step = round(detail_font.size * 1.35)

    def label(x: int, y: int, text: str, font, available: int, *, centered: bool = False) -> None:
        text, font = _fit(text, font, available)
        draw.text((x, y), text, fill=0, font=font, anchor="mt" if centered else "lt")

    title_height = heading_font.size + 4 if card.title else 0
    if top + title_height + value_font.size > bottom:
        title_height = 0
    if title_height:
        label(left, top, card.title, heading_font, width)
    current_y = top + title_height
    current_icon = min(max(12, round(33 * scale)), width // 3, max(1, height - title_height))
    if current_icon >= 4:
        canvas.paste(weather_symbol(card.weather_icon, current_icon), (left, current_y))
    value_x = left + current_icon + 4
    if current_y + value_font.size <= bottom:
        label(value_x, current_y + max(0, (current_icon - value_font.size) // 2), card.value, value_font, right - value_x)
    detail_y = current_y + max(current_icon, value_font.size) + 3

    footer_font = _body_font(max(7, round(9 * scale)))
    if card.attribution and bottom - detail_y >= footer_font.size + step:
        bottom -= footer_font.size + 2
        label(left, bottom, card.attribution, footer_font, width)

    if card.forecast:
        column_width = width // len(card.forecast)
        forecast_icon = min(max(11, round(23 * scale)), column_width - 2)
        has_rain = any(day.rain for day in card.forecast)
        forecast_height = step * (4 if has_rain else 3) + forecast_icon + 5
        forecast_y = bottom - forecast_height
        if forecast_icon >= 4 and forecast_y >= detail_y:
            draw.line((left, forecast_y, right - 1, forecast_y), fill=0)
            for index, day in enumerate(card.forecast):
                center = left + (2 * index + 1) * width // (2 * len(card.forecast))
                row = forecast_y + 5
                label(center, row, day.weekday, detail_font, column_width - 2, centered=True)
                row += step
                canvas.paste(weather_symbol(day.icon, forecast_icon), (center - forecast_icon // 2, row))
                row += forecast_icon
                for text in (day.high, day.low, day.rain):
                    if text:
                        label(center, row, text, detail_font, column_width - 2, centered=True)
                    row += step
            bottom = forecast_y - 2

    for line in card.lines:
        if detail_y + detail_font.size > bottom:
            break
        label(left, detail_y, line, detail_font, width)
        detail_y += step


def _draw_thermostat(draw, bounds: tuple[int, int, int, int], card: Card, scale: float) -> bool:
    gauge = card.thermostat
    if gauge is None:
        return False
    left, top, right, bottom = bounds
    width = right - left
    detail_font = _body_font(max(8, round(13 * scale)))
    heading_font = _font(max(8, round(14 * scale)), True)
    target_font = _font(max(10, round(27 * scale)), True)
    title_height = heading_font.size + 4 if card.title else 0
    footer = detail_font.size + 3 if gauge.mode else 0
    diameter = min(width - 10, bottom - top - title_height - footer - detail_font.size - 6, max(64, round(220 * scale)))
    if diameter < 48:
        return False
    center = (left + right) / 2
    radius = diameter / 2
    gauge_top = top + title_height + 4
    center_y = gauge_top + radius
    stroke = max(2, round(6 * scale))
    arc = (center - radius, gauge_top, center + radius, gauge_top + diameter)
    if card.title:
        draw.text((center, top), _ellipsize(card.title, heading_font, width), fill=0, font=heading_font, anchor="mt")
    draw.arc(arc, start=135, end=405, fill=0, width=max(1, stroke // 3))

    def marker(fraction: float, marker_radius: float, fill: int) -> None:
        angle = radians(135 + fraction * 270)
        track_radius = radius - (stroke - 1) / 2
        x, y = center + track_radius * cos(angle), center_y + track_radius * sin(angle)
        draw.ellipse((x - marker_radius, y - marker_radius, x + marker_radius, y + marker_radius), fill=fill, outline=0, width=1)

    if gauge.target_fraction is not None:
        if gauge.target_fraction > 0:
            draw.arc(arc, start=135, end=135 + gauge.target_fraction * 270, fill=0, width=stroke)
        marker(gauge.target_fraction, max(3, stroke * 0.85), 0)
    if gauge.actual_fraction is not None:
        marker(gauge.actual_fraction, max(3, stroke * 0.7), 255)
    target_y = center_y - target_font.size
    interior = round(diameter * 0.71)
    draw.text((center, target_y), _ellipsize(gauge.target, target_font, interior), fill=0, font=target_font, anchor="mt")
    detail_y = center_y + 2
    text, font = _fit(gauge.target_label, detail_font, interior)
    draw.text((center, detail_y), text, fill=0, font=font, anchor="mt")
    actual_y = detail_y + detail_font.size + 3
    if actual_y + detail_font.size < gauge_top + diameter:
        text, font = _fit(f"{gauge.actual_label}: {gauge.actual}", detail_font, interior)
        draw.text((center, actual_y), text, fill=0, font=font, anchor="mt")
    range_y = gauge_top + diameter + 1
    draw.text((center - radius * 0.73, range_y), gauge.minimum, fill=0, font=detail_font, anchor="mt")
    draw.text((center + radius * 0.73, range_y), gauge.maximum, fill=0, font=detail_font, anchor="mt")
    if gauge.mode:
        draw.text((center, range_y + detail_font.size + 3), _ellipsize(gauge.mode, detail_font, width), fill=0, font=detail_font, anchor="mt")
    return True


def _draw_gauge(draw, bounds: tuple[int, int, int, int], title: str, gauge: ValueGauge, scale: float) -> bool:
    left, top, right, bottom = bounds
    width = right - left
    heading_font = _font(max(8, round(14 * scale)), True)
    detail_font = _body_font(max(8, round(13 * scale)))
    title_height = heading_font.size + 6 if title else 0
    available = bottom - top - title_height
    if gauge.circle:
        radius = min(width, available) // 2
        height = 2 * radius
    else:
        footer = detail_font.size + 4
        radius = min(width // 2, available - footer)
        height = radius + footer
    if radius < 26:
        return False
    center_x = (left + right) // 2
    arc_top = top + title_height + (available - height) // 2
    center_y = arc_top + radius
    stroke = max(5, round(radius * 0.2))
    outer = (center_x - radius, arc_top, center_x + radius, arc_top + 2 * radius)
    inner = (outer[0] + 1, outer[1] + 1, outer[2] - 1, outer[3] - 1)
    if title:
        draw.text((center_x, top), _ellipsize(title, heading_font, width), fill=0, font=heading_font, anchor="mt")

    # An outlined track, filled up to the value.
    begin, sweep = (-90, 360) if gauge.circle else (180, 180)
    cap = 0 if gauge.circle else degrees(1.5 / (radius - stroke))
    draw.arc(outer, start=begin, end=begin + sweep, fill=0, width=stroke)
    filled = max(cap, sweep * gauge.fraction)
    # Pillow would draw the long way round if the start lay behind the end.
    if filled < sweep - cap:
        draw.arc(inner, start=begin + filled, end=begin + sweep - cap, fill=255, width=stroke - 2)

    interior = round((radius - stroke) * 1.6)
    size = max(10, round(radius * 0.42))
    text = _single_line(gauge.value)
    while size > 10 and _font(size, True).getlength(text) > interior:
        size -= 1
    value_font = _font(size, True)
    value_y = center_y - (size + detail_font.size + 4 if gauge.unit else size) // 2 if gauge.circle else center_y - size
    draw.text((center_x, value_y), _ellipsize(text, value_font, interior), fill=0, font=value_font, anchor="mt")
    unit_y = value_y + size + 4
    if not gauge.circle:
        # Centred below the ends of the arc, but never beyond the card.
        for text, middle in ((gauge.minimum, outer[0] + stroke / 2), (gauge.maximum, outer[2] - stroke / 2)):
            text, font = _fit(text, detail_font, width // 2 - 2)
            half = font.getlength(text) / 2
            middle = max(left + half, min(right - half, middle))
            draw.text((middle, unit_y), text, fill=0, font=font, anchor="mt")
            interior = min(interior, round(2 * (abs(center_x - middle) - half)) - 6)
    unit, unit_font = _fit(gauge.unit, detail_font, interior)
    draw.text((center_x, unit_y), unit, fill=0, font=unit_font, anchor="mt")
    return True


def _draw_chart(draw, bounds: tuple[int, int, int, int], history: History, scale: float, *, axes: bool) -> None:
    left, top, right, bottom = bounds
    font = _body_font(max(8, round(12 * scale)))
    if right - left < 24 or bottom - top < 12:
        return
    columns = bars(history, (right - left) // 4) if history.bar_seconds else []
    values = [value for _, _, value in columns] + [0.0] if columns else [value for _, value, _ in history.points]
    axes = axes and bottom - top >= 5 * font.size
    ticks, decimals = value_ticks(min(values), max(values), max(2, min(6, (bottom - top) // (3 * font.size))))
    if not axes and min(values) < max(values):
        ticks = [min(values), max(values)]  # nothing to label, so use the full height
    if axes:
        labels = [format_number(tick, history.region, decimals=decimals) for tick in ticks]
        label_width = round(max(map(font.getlength, labels)))
        bottom -= font.size + 5
        top += font.size // 2
        if label_width <= (right - left) // 3:
            left += label_width + 5
        else:
            labels = []

    def x(timestamp: float) -> float:
        return left + (timestamp - history.start) / (history.end - history.start) * (right - left)

    def y(value: float) -> int:
        return round(bottom - (value - ticks[0]) / (ticks[-1] - ticks[0]) * (bottom - top))

    if axes:
        for tick, text in zip(ticks, labels, strict=False):
            draw.text((left - 5, y(tick)), text, fill=0, font=font, anchor="rm")
        for tick in ticks:
            draw.point([(column, y(tick)) for column in range(left, right, 4)], fill=0)
        spacing = font.getlength("00.00.") + font.size
        free = bounds[0]
        for timestamp, text in time_ticks(history, int((right - left) // spacing)):
            half = font.getlength(text) / 2
            position = x(timestamp)
            center = max(bounds[0] + half, min(right - half, position))
            draw.line((position, bottom, position, bottom + 3), fill=0)
            if center - half >= free:
                draw.text((center, bottom + 5), text, fill=0, font=font, anchor="mt")
                free = center + half + 3
    draw.line((left, y(0) if columns else bottom, right, y(0) if columns else bottom), fill=0)
    if columns:
        for start, end, value in columns:
            first, last = round(x(start)), round(x(end))
            upper, lower = sorted((y(0), y(value)))
            draw.rectangle((first, upper, max(first, last - 2), lower), fill=0)
        return
    stroke = max(2, round(2 * scale))
    line = [(x(timestamp), y(value)) for timestamp, value, _ in history.points]
    if len(line) == 1:
        draw.circle(line[0], stroke, fill=0)
    else:
        draw.line(line, fill=0, width=stroke)


def _draw_agenda(draw, bounds: tuple[int, int, int, int], card: Card, scale: float) -> None:
    left, top, right, bottom = bounds
    width = right - left
    font = _body_font(max(8, round(15 * scale)))
    bold = _font(font.size, True)
    step = round(font.size * 1.35)
    date_space = min(width // 2, round(max(bold.getlength(_single_line(day.label)) for day in card.agenda)) + 7)
    event_width = width - date_space
    y = top
    if card.title and y + step + 3 + font.size <= bottom:
        draw.text((left, y), _ellipsize(card.title, bold, width), fill=0, font=bold, anchor="lt")
        y += step + 3
    for day in card.agenda:
        if y + font.size > bottom:
            break
        date_font = bold if day.today else font
        draw.text((left, y), _ellipsize(day.label, date_font, date_space - 3), fill=0, font=date_font, anchor="lt")
        for event in day.events:
            for line in _wrap(event, font, event_width):
                if y + font.size > bottom:
                    return
                draw.text((left + date_space, y), _ellipsize(line, font, event_width), fill=0, font=font, anchor="lt")
                y += step
        y += 2


def _draw_card(canvas, draw, box: tuple[int, int, int, int], card: Card, scale: float, outline: bool) -> None:
    left, top, right, bottom = box
    padding = max(2, round(8 * scale))
    if outline:
        draw.rounded_rectangle(box, radius=max(2, round(5 * scale)), outline=0)
    width = right - left - 2 * padding
    y = top + padding
    if width < 5:
        return
    bounds = (left + padding, y, right - padding, bottom - padding)
    if card.weather_icon:
        _draw_weather_card(canvas, draw, bounds, card, scale)
        return
    if card.agenda:
        _draw_agenda(draw, bounds, card, scale)
        return
    if card.thermostat:
        if _draw_thermostat(draw, bounds, card, scale):
            return
        gauge = card.thermostat
        card = Card(card.title, f"{gauge.target} {gauge.target_label}", (f"{gauge.actual_label}: {gauge.actual}",))
    if card.gauge and _draw_gauge(draw, bounds, card.title, card.gauge, scale):
        return

    def pixels(size: int) -> int:
        return max(8, round(size * scale))

    def draw_line(text: str, size: int, *, bold: bool = False) -> None:
        nonlocal y
        font = _font(size, True) if bold else _body_font(size)
        if y + size > bottom - padding:
            return
        if bold:
            text = _ellipsize(text, font, width)
        else:
            text, font = _fit(text, font, width)
        offset = {"center": (width - font.getlength(text)) / 2, "right": width - font.getlength(text)}.get(card.align, 0)
        draw.text((left + padding + offset, y), text, fill=0, font=font, anchor="lt")
        y += _line_height(size)

    if card.text is not None:
        size = pixels(card.text_size)
        for line in _wrap(card.text, _body_font(size), width):
            draw_line(line, size)
        return
    title_size, value_size = pixels(14), pixels(28)
    available = bottom - padding - y
    below_title = available - _line_height(title_size)
    if card.title and card.value and below_title < min(title_size, value_size):
        # Too low for two lines: the label shares one with the value, which comes first.
        value_size = max(8, min(value_size, available))
        title_size = min(title_size, value_size)
        if available >= value_size:
            value_font, title_font = _font(value_size, True), _body_font(title_size)
            value = _ellipsize(card.value, value_font, width)
            value_width = value_font.getlength(value)
            title = _ellipsize(card.title, title_font, width - round(value_width) - title_size)
            draw.text((left + padding, y), title, fill=0, font=title_font, anchor="lt")
            draw.text((right - padding - value_width, y), value, fill=0, font=value_font, anchor="lt")
        return
    if card.title:
        draw_line(card.title, title_size)
    if card.value:
        draw_line(card.value, max(8, min(value_size, bottom - padding - y)), bold=True)
    for line in card.lines:
        draw_line(line, pixels(card.text_size))
    if card.chart:
        _draw_chart(draw, (left + padding, y, right - padding, bottom - padding), card.chart, scale, axes=not card.value)


def draw_page(display: Display, page: PageConfig, cards: list[tuple[WidgetInstance, Card]]) -> RenderedImage:
    """Lay out the original grid within the selected viewport and encode for the panel."""
    from PIL import Image, ImageDraw

    canvas = Image.new("L", (display.width, display.height), color=255)
    draw = ImageDraw.Draw(canvas)
    view_w, view_h = display.viewport()
    cols = max(1, page.grid_cols)
    cell_w, cell_h = max(1, page.grid_cell_width), max(1, page.grid_row_height)
    widgets = [widget for widget in page.widgets if widget.x >= 0 and widget.y >= 0 and widget.w > 0 and widget.h > 0]
    rows = max((widget.y + widget.h for widget in widgets), default=1)
    cols = max(cols, max((widget.x + widget.w for widget in widgets), default=1))
    margin = min(12, view_w // 16, view_h // 16)
    available_w, available_h = view_w - 2 * margin, view_h - 2 * margin
    scale = min(available_w / (cols * cell_w), available_h / (rows * cell_h))
    start_x = (display.width - cols * cell_w * scale) / 2
    start_y = (display.height - view_h) / 2 + margin
    gap = min(4, round(3 * scale))
    for widget, card in cards:
        if widget not in widgets:
            continue
        left, right = (round(start_x + position * cell_w * scale) for position in (widget.x, widget.x + widget.w))
        top, bottom = (round(start_y + position * cell_h * scale) for position in (widget.y, widget.y + widget.h))
        if right - left <= 2 * gap + 4 or bottom - top <= 2 * gap + 4:
            continue
        box = (left + gap, top + gap, right - gap - 1, bottom - gap - 1)
        _draw_card(canvas, draw, box, card, scale, outline=widget.config.get("chrome_variant") != "flat")
    return _encode(display, canvas)


def draw_notice(display: Display, message: str) -> RenderedImage:
    """Tell the person at the panel why no Visu page is shown yet."""
    from PIL import Image, ImageDraw

    canvas = Image.new("L", (display.width, display.height), color=255)
    draw = ImageDraw.Draw(canvas)
    size = max(8, min(display.width, display.height) // 18)
    font, bold = _body_font(size), _font(round(size * 1.4), True)
    width = display.width * 9 // 10
    lines = [("open bridge server", font), (display.name, bold), *((line, font) for line in _wrap(message, font, width))]
    y = max(0, (display.height - sum(_line_height(line_font.size) for _, line_font in lines)) // 2)
    for text, line_font in lines:
        draw.text((display.width / 2, y), _ellipsize(text, line_font, width), fill=0, font=line_font, anchor="mt")
        y += _line_height(line_font.size)
    return _encode(display, canvas)


def _encode(display: Display, canvas) -> RenderedImage:
    from PIL import Image

    output = io.BytesIO()
    monochrome = canvas.convert("1", dither=Image.Dither.NONE)
    if (display.width, display.height) == (800, 480):
        monochrome.save(output, format="BMP")
        return RenderedImage(output.getvalue(), "image/bmp")
    monochrome.save(output, format="PNG", optimize=True)
    return RenderedImage(output.getvalue(), "image/png")


@dataclass
class _CacheEntry:
    config: Display
    image: RenderedImage | None = None
    created_at: int = 0
    due: float = 0
    task: asyncio.Task | None = None
    failed: bool = False
    announced: RenderedImage | None = None


@dataclass(frozen=True)
class Frame:
    image: RenderedImage
    created_at: int
    refresh_rate: int


@dataclass(frozen=True)
class _WeatherEntry:
    due: float
    payload: object


class DisplayRenderer:
    def __init__(self) -> None:
        self._entries: dict[str, _CacheEntry] = {}
        self._weather: OrderedDict[str, _WeatherEntry] = OrderedDict()
        self._limit = asyncio.Semaphore(1)
        self._weather_limit = asyncio.Semaphore(4)

    def discard_unconfigured(self, devices: list[Display]) -> None:
        configs = {device.mac: device for device in devices}
        for mac, entry in list(self._entries.items()):
            config = configs.get(mac)
            if config is not None and config == entry.config.model_copy(update={"refresh_rate": config.refresh_rate}):
                # The interval does not affect the image, which may already be announced to the device.
                entry.config = config
            else:
                if entry.task:
                    entry.task.cancel()
                del self._entries[mac]

    def get(self, device: Display, *, refresh: bool) -> tuple[RenderedImage | None, int]:
        entry = self._entries.get(device.mac)
        if entry is None:
            entry = self._entries[device.mac] = _CacheEntry(device)
        if refresh and entry.task is None and time.monotonic() >= entry.due:
            entry.task = asyncio.create_task(self._render(entry))
        return entry.image, entry.created_at

    async def frame(self, device: Display) -> Frame:
        """Return an up-to-date image, or a notice while there is none."""
        self.get(device, refresh=True)
        entry = self._entries[device.mac]
        if entry.task:
            await asyncio.wait({entry.task}, timeout=FRAME_WAIT_SECONDS)
        if entry.image is not None:
            frame = Frame(entry.image, entry.created_at, device.refresh_rate)
        else:
            row = await get_db().fetchone("SELECT value FROM app_settings WHERE key = 'language'")
            message = translate("page_failed" if entry.failed else "page_pending", row["value"] if row else "de")
            notice = await asyncio.to_thread(draw_notice, device, message)
            frame = Frame(notice, 0, min(device.refresh_rate, 300) if entry.failed else 60)
        entry.announced = frame.image
        return frame

    def announced(self, device: Display) -> RenderedImage | None:
        """The image the device was last told about.

        The firmware caches images by file name, so the download must match the
        announcement even if a newer render finished in between.
        """
        entry = self._entries.get(device.mac)
        return (entry.announced or entry.image) if entry else None

    async def _weather_data(self, url: str, seconds: int) -> object:
        from fastapi import HTTPException

        from obs.api.v1.weather import fetch_weather_data

        previous = self._weather.get(url)
        if previous is not None and previous.due > time.monotonic():
            self._weather.move_to_end(url)
            return previous.payload
        try:
            # Includes the wait for a free slot, so many slow providers cannot add up.
            async with asyncio.timeout(_WEATHER_TIMEOUT_SECONDS), self._weather_limit:
                payload = await fetch_weather_data(url)
            entry = _WeatherEntry(time.monotonic() + seconds, payload)
        except (HTTPException, OSError):  # TimeoutError is an OSError
            # A provider outage must leave the other widgets and their current values visible.
            logger.warning("Could not update weather for an e-ink display")
            entry = _WeatherEntry(time.monotonic() + 30, previous.payload if previous else None)
        self._weather[url] = entry
        self._weather.move_to_end(url)
        if len(self._weather) > 128:
            self._weather.popitem(last=False)
        return entry.payload

    async def _history_data(self, request: HistoryRequest, now: datetime, zone: tzinfo, region: str) -> History | None:
        try:
            async with asyncio.timeout(_HISTORY_TIMEOUT_SECONDS):
                return await read_history(request, now, zone, region)
        except Exception:
            # The database may be remote; without it the current values stay visible.
            logger.warning("Could not read the history of %s for an e-ink display", request.datapoint_id, exc_info=True)
            return None

    async def _read_cards(self, db: Database, page: PageConfig) -> list[tuple[WidgetInstance, Card]]:
        settings = await db.fetchall("SELECT key, value FROM app_settings WHERE key IN ('language', 'region_format', 'timezone')")
        prefs = {row["key"]: row["value"] for row in settings}
        language = prefs.get("language", "de")
        region = resolve_region_format(prefs.get("region_format"), language)
        widgets = [widget for widget in page.widgets if widget.type in SUPPORTED_WIDGETS]
        urls = {}
        for widget in widgets:
            url = widget.config.get("url")
            if widget.type == "Wetter" and isinstance(url, str) and url.strip():
                interval = count(widget.config.get("refreshInterval"), 600, 60, 86400)
                urls[url] = min(interval, urls.get(url, interval))
        now = datetime.now(UTC)
        timezone = prefs.get("timezone", "Europe/Zurich")
        requests = {widget.id: request for widget in widgets if (request := history_request(widget))}
        unique = list(dict.fromkeys(requests.values()))
        payloads, series = await asyncio.gather(
            asyncio.gather(*(self._weather_data(url.strip(), seconds) for url, seconds in urls.items())),
            asyncio.gather(*(self._history_data(request, now, timezone_or_utc(timezone), region) for request in unique)),
        )
        weather = dict(zip(urls, payloads, strict=True))
        histories = dict(zip(unique, series, strict=True))
        readings = _read_data(widgets)
        return [
            (
                widget,
                widget_card(
                    widget,
                    readings,
                    weather.get(str(widget.config.get("url", ""))),
                    region,
                    language,
                    timezone=timezone,
                    now=now,
                    history=histories.get(requests.get(widget.id)),
                ),
            )
            for widget in widgets
        ]

    async def _render(self, entry: _CacheEntry) -> None:
        try:
            async with self._limit, asyncio.timeout(25):
                db = get_db()
                if not await page_is_renderable(db, entry.config.page_id):
                    return
                row = await db.fetchone("SELECT page_config FROM visu_nodes WHERE id = ? AND type = 'PAGE'", (str(entry.config.page_id),))
                if row is None:
                    return
                page = PageConfig.model_validate_json(row["page_config"]) if row["page_config"] else PageConfig()
                cards = await self._read_cards(db, page)
                image = await asyncio.to_thread(draw_page, entry.config, page, cards)
                if image != entry.image:
                    entry.image = image
                    entry.created_at = int(time.time())
            entry.failed = False
            entry.due = time.monotonic() + _MIN_RENDER_INTERVAL
        except Exception:
            logger.exception("Could not render e-ink Visu page %s", entry.config.page_id)
            entry.failed = True
            entry.due = time.monotonic() + _MIN_RENDER_INTERVAL
        finally:
            entry.task = None

    async def close(self) -> None:
        tasks = [entry.task for entry in self._entries.values() if entry.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._entries.clear()
        self._weather.clear()
