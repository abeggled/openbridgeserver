"""KNX Project Import API

POST /api/v1/knxproj/import          — .knxproj hochladen, GAs importieren
GET  /api/v1/knxproj/group-addresses — importierte GAs abfragen (Suche)
DELETE /api/v1/knxproj/group-addresses — alle GAs löschen
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid as uuid_mod
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from obs.adapters.knx.group_address import (
    DEFAULT_GROUP_ADDRESS_STYLE,
    InvalidGroupAddress,
    format_ga,
    normalize_ga,
    try_normalize_ga,
)
from obs.api.audit import AuditOutcome, contract_audit, set_contract_audit_outcome, set_contract_audit_summary
from obs.api.auth import Principal, get_admin_user, get_current_principal, get_current_user
from obs.api.authz import AuthzAction
from obs.api.authz_service import filter_authorized_datapoints, filter_authorized_hierarchy_nodes
from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy
from obs.api.v1.services.knx_traceability import (
    KnxDeviceDatapointsContextOut,
    KnxTraceDatapointOut,
    build_device_datapoints_context,
    ga_order_by_sql,
    pa_order_by_sql,
)
from obs.core.system_datapoints import is_system_datapoint
from obs.db.database import Database, get_db
from obs.knxproj.parser import (
    parse_knxproj_devices,
    parse_knxproj_locations,
    parse_knxproj_trades,
    parse_knxproj_with_style,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["knxproj"])


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


_HIERARCHY_MODE_NAMES = {
    "groups": "ETS Gruppenadressen",
    "mid": "ETS Haupt- und Mittelgruppen",
    "flat": "ETS Gruppenadressen flach",
    "buildings": "ETS Gebäude und Räume",
    "trades": "ETS Gewerke",
}


class HierarchyImportResult(BaseModel):
    mode: str
    status: str
    tree_id: str | None = None
    tree_name: str | None = None
    nodes_created: int = 0
    links_created: int = 0
    trees_replaced: int = 0
    message: str


class ImportResult(BaseModel):
    imported: int
    created: int = 0
    updated: int = 0
    # Gruppenadressen, die ein schreibgeschützter System-Datenpunkt (#1370) bereits
    # bedient: kein DataPoint angelegt, damit die GA nicht doppelt beschrieben wird.
    skipped_system: int = 0
    # Gruppenadressen, die eine Verknüpfung dieser Instanz nur als Rückmelde-GA nutzt
    # (#1313): kein eigener DataPoint angelegt.
    skipped_state: int = 0
    # Verknüpfungen, die ihren DPT behalten, weil ihr DataPoint Texte behält, die sie mit
    # dem neuen nicht übertragen könnten (#1313).
    kept_dpt: int = 0
    locations: int = 0
    functions: int = 0
    trades: int = 0
    hierarchies: list[HierarchyImportResult] = []
    group_address_style: str | None = None  # nur .knxproj-Import: ThreeLevel/TwoLevel/Free
    message: str


class GroupAddressOut(BaseModel):
    address: str
    name: str
    description: str
    dpt: str | None
    imported_at: str


class GroupAddressMergeConflict(BaseModel):
    """Two spellings of one address disagreed when migration V56 merged them (#1296)."""

    address: str
    spelling: str
    field: str
    kept: str
    dropped: str


class GroupAddressPage(BaseModel):
    total: int
    items: list[GroupAddressOut]
    merge_conflicts: list[GroupAddressMergeConflict] = Field(default_factory=list)
    # Adressen sind intern dreistufig; der Stil sagt der GUI, wie sie anzuzeigen sind.
    group_address_style: str = DEFAULT_GROUP_ADDRESS_STYLE


class KnxCommObjectOut(BaseModel):
    id: str
    number: str
    name: str
    datapoint_type: str
    ga_addresses: list[str]
    datapoints: list[KnxTraceDatapointOut] = Field(default_factory=list)


class KnxHierarchyLinkOut(BaseModel):
    tree_id: str
    tree_name: str
    node_id: str
    node_name: str
    node_path: list[str] = Field(default_factory=list)
    display_depth: int = 0


class KnxDeviceOut(BaseModel):
    pa: str
    name: str
    manufacturer: str
    order_number: str
    app_ref: str
    imported_at: str
    hierarchy_links: list[KnxHierarchyLinkOut] = Field(default_factory=list)


class KnxDeviceDetailOut(KnxDeviceOut):
    comm_objects: list[KnxCommObjectOut]


class KnxDeviceHierarchyLinksIn(BaseModel):
    node_ids: list[str] = Field(default_factory=list)


class KnxDevicePage(BaseModel):
    items: list[KnxDeviceOut]
    total: int
    page: int
    size: int
    pages: int


# ---------------------------------------------------------------------------
# Bulk DataPoint + Binding import helper
# ---------------------------------------------------------------------------


def _type_of_dpt(dpt: str | None) -> tuple[str, str | None]:
    """data_type and unit of a DPT; UNKNOWN without a DPT or for one OBS does not know."""
    from obs.adapters.knx.dpt_registry import DPTRegistry

    dpt_def = DPTRegistry.get(dpt) if dpt else None
    if dpt_def and dpt_def.dpt_id != "UNKNOWN":
        return dpt_def.data_type, dpt_def.unit or None
    return "UNKNOWN", None


def _default_dpt() -> str:
    """The DPT the adapter uses for a KNX binding without ``dpt_id``. An empty one is not absent: it means UNKNOWN there."""
    from obs.adapters.knx.adapter import KnxBindingConfig

    return KnxBindingConfig.model_fields["dpt_id"].default


# Zwischen Lesen und Schreiben kann ein Binding eine andere GA oder einen anderen DPT bekommen
# haben; dann gilt der Wert aus dem Projekt nicht mehr dafür (#1313).
_BINDING_UNCHANGED_SQL = "json_extract(config, '$.group_address') IS ? AND json_extract(config, '$.dpt_id') IS ?"
_BINDING_STILL_THERE_SQL = f"EXISTS (SELECT 1 FROM adapter_bindings WHERE id=? AND {_BINDING_UNCHANGED_SQL})"


def _value_map(raw: str | None) -> dict[str, str]:
    """The stored value map of a binding; empty without one."""
    return (json.loads(raw) if raw else None) or {}


def _map_fits(value_map: dict[str, str], direction: str, data_type: str) -> bool:
    """Whether a DataPoint of ``data_type`` can hold the values it exchanges with a binding's value map.

    A reading binding delivers the mapped values as they are: the text "50" is no INTEGER, and
    OBS drops it. A write-only one looks up the values of the DataPoint, so each key must be
    the text of a value of that type.
    """
    from obs.core.transformation import apply_value_map
    from obs.models.types import DataTypeRegistry, coerce_text_value_for_type

    if data_type == "UNKNOWN":
        return True
    if direction != "DEST":
        return all(DataTypeRegistry.get(data_type).accepts(value) for value in value_map.values())
    try:
        return all(apply_value_map(coerce_text_value_for_type(key, data_type), {key: value_map}) is value_map for key in value_map)
    except ValueError:
        return False


def _formula_fits(formula: str, dpt: str | None, data_type: str) -> bool:
    """Whether a DataPoint of ``data_type`` takes what a reading binding's formula makes of telegrams of ``dpt``.

    It is applied to some decoded payloads, as the adapter does. That shows what does not fit,
    but no proof that every telegram gives an int: see :func:`_conversion_keeps_type`.
    """
    from obs.adapters.knx.dpt_registry import DPTRegistry
    from obs.core.formula import apply_formula
    from obs.models.types import DataTypeRegistry

    definition = DPTRegistry.get(dpt or "")
    for byte in (0x00, 0x01, 0x33, 0xFF):
        try:
            value = definition.decoder(bytes([byte] * definition.size_bytes))
        except ValueError:
            continue  # no valid value, e.g. month 0
        if not DataTypeRegistry.get(data_type).accepts(apply_formula(formula, value)):
            return False
    return True


def _conversion_keeps_type(binding: Any, current: str, dpt: str | None) -> bool:
    """Whether what a binding's value map or formula exchanges fits the current type of its DataPoint, but not that of ``dpt``."""
    new = _type_of_dpt(dpt)[0]
    value_map, direction, formula = _value_map(binding["value_map"]), binding["direction"], binding["value_formula"]
    if _map_fits(value_map, direction, current) and not _map_fits(value_map, direction, new):
        return True
    if not formula or direction == "DEST" or not _formula_fits(formula, dpt, current):
        return False
    # A formula may give a float for any single telegram. FLOAT and UNKNOWN take ints too, so
    # they are never narrowed to INTEGER, whatever the samples say.
    return (new == "INTEGER" and current in ("FLOAT", "UNKNOWN")) or not _formula_fits(formula, dpt, new)


def _holds(data_type: str, value_type: str) -> bool:
    """Whether a DataPoint of ``data_type`` takes the values of ``value_type``: FLOAT takes ints too."""
    return data_type == value_type or (data_type, value_type) == ("FLOAT", "INTEGER")


async def _fits_all_readers(db: Database, dp_id: str, data_type: str, binding_id: str, changed: dict[str, str]) -> bool:
    """Whether a DataPoint without a known type may take ``data_type`` from the binding ``binding_id``.

    UNKNOWN takes any value. A type that does not fit what another enabled reading binding
    delivers would make OBS drop values, so it stays UNKNOWN then. The values of another
    adapter or an unknown DPT say nothing: beside them only a reading binding sets the type.
    """
    rows = await db.fetchall(
        """SELECT id, direction, value_map, value_formula, UPPER(adapter_type)='KNX' AS is_knx,
                  CASE WHEN json_type(config, '$.dpt_id') IS NULL THEN ? ELSE json_extract(config, '$.dpt_id') END AS dpt_id
           FROM adapter_bindings WHERE datapoint_id=? AND enabled AND direction IN ('SOURCE', 'BOTH')""",
        (_default_dpt(), dp_id),
    )
    reads_itself = any(row["id"] == binding_id for row in rows)
    for row in rows:
        dpt = changed.get(row["id"], row["dpt_id"])
        value_map, value_type = _value_map(row["value_map"]), _type_of_dpt(dpt)[0]
        if row["id"] == binding_id:
            continue  # _conversion_keeps_type() has checked it
        if not row["is_knx"] or value_type == "UNKNOWN":
            fits = reads_itself
        elif value_map:
            fits = _map_fits(value_map, row["direction"], data_type)
        elif row["value_formula"]:
            fits = data_type != "INTEGER" and _formula_fits(row["value_formula"], dpt, data_type)
        else:
            fits = _holds(data_type, value_type)
        if not fits:
            return False
    return True


async def _type_updates(db: Database, adapter_instance_id: str, changed: dict[str, str]) -> list[tuple[str, str | None, str, str]]:
    """(data type, unit, DataPoint id, binding id) for DataPoints whose bindings get another DPT (binding id → DPT).

    A DataPoint may have several bindings, also of other instances or adapters. Its type
    follows the one it came from, in this order:

    1. an enabled reading KNX binding whose values fit the type, because they have to keep
       fitting: by its stored DPT, or because its value map or formula produces the type.
    2. an enabled reading binding of another adapter. Its values have no DPT to follow.
    3. a write-only or disabled KNX binding whose stored DPT fits the type.
    4. any other one.

    Among equals one that fits the unit too wins. Then a changed reading one wins if its new
    values no longer fit the type, then an unchanged one, so the type stays.
    It also stays if the values of the binding's map or formula fit it, but not the new one. A DataPoint
    without a known type takes the new one, if possible of a reading binding (#1313).
    """
    rows = await db.fetchall(
        """SELECT ab.id, ab.datapoint_id, ab.direction, ab.value_map, ab.value_formula, dp.data_type, dp.unit,
                  UPPER(ab.adapter_type)='KNX' AS is_knx,
                  ab.enabled AND ab.direction IN ('SOURCE', 'BOTH') AS reads,
                  CASE WHEN UPPER(ab.adapter_type)='KNX' AND json_type(ab.config, '$.dpt_id') IS NULL THEN ?
                       ELSE json_extract(ab.config, '$.dpt_id') END AS dpt_id
           FROM adapter_bindings ab JOIN datapoints dp ON dp.id = ab.datapoint_id
           WHERE ab.datapoint_id IN (SELECT datapoint_id FROM adapter_bindings WHERE adapter_instance_id=?)
           ORDER BY ab.created_at, ab.rowid""",
        (_default_dpt(), adapter_instance_id),
    )
    origins: dict[str, tuple[tuple, Any, bool]] = {}
    for row in rows:
        data_type, unit = _type_of_dpt(row["dpt_id"])
        reads, is_changed = bool(row["reads"]), row["id"] in changed
        converted = False
        if row["data_type"] == "UNKNOWN":
            rank: tuple = (is_changed, reads)
        else:
            same_type = data_type == row["data_type"]
            if reads and not same_type and row["is_knx"]:
                value_map, formula = _value_map(row["value_map"]), row["value_formula"]
                converted = bool(value_map) and _map_fits(value_map, row["direction"], row["data_type"])
                converted = converted or (bool(formula) and _formula_fits(formula, row["dpt_id"], row["data_type"]))
            if reads and (same_type or converted):
                order = 3
            elif reads and not row["is_knx"]:
                order = 2
            else:
                order = int(same_type)
            outgrown = (
                order == 3
                and is_changed
                and not converted
                and not _holds(row["data_type"], _type_of_dpt(changed[row["id"]])[0])
                and not _conversion_keeps_type(row, row["data_type"], changed[row["id"]])
            )
            rank = (order, reads, converted or (same_type and unit == (row["unit"] or None)), outgrown, not is_changed)
        if row["datapoint_id"] not in origins or rank > origins[row["datapoint_id"]][0]:
            origins[row["datapoint_id"]] = (rank, row, converted)
    updates = []
    for dp_id, (_rank, row, converted) in origins.items():
        if row["id"] in changed and not converted:
            dpt = changed[row["id"]]
            if not _conversion_keeps_type(row, row["data_type"], dpt):
                updates.append((*_type_of_dpt(dpt), dp_id, row["id"]))
    return updates


class _DptChange(NamedTuple):
    """A new DPT for an existing binding; ``unchanged`` is the state it was read in."""

    dpt: str
    row_ts: str
    unchanged: tuple
    dp_id: str
    address: str
    replaced: str | None  # the DPT the adapter used so far


async def _rejected_types(db: Database, types: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Those (DataPoint id, new data type) that a binding of the DataPoint cannot take.

    The same check guards the DataPoint PATCH, e.g. for a Modbus text register, which needs
    a STRING object (#1548). The import then keeps the type instead of failing as a whole.
    """
    from obs.api.v1.bindings import find_binding_rejecting_data_type

    rejected = set()
    for dp_id, data_type in sorted(types):
        message = await find_binding_rejecting_data_type(db, dp_id, data_type)
        if message is not None:
            rejected.add((dp_id, data_type))
            logger.warning("KNX-Import: Datentyp des DataPoints %s bleibt. %s", dp_id, message)
    return rejected


def _loses_texts(old: str | None, new: str) -> bool:
    """Whether a KNX binding of an object that keeps its texts could exchange them with DPT ``old``, but not with ``new``.

    Then the binding keeps its DPT (#1313). Between numeric DPTs nothing is lost: both encode
    a text like "50", and only the one from the project gives the receiver the right value.
    A value map does not help: it passes on every text without an entry as it is.
    """
    from obs.adapters.knx.dpt_registry import DPTRegistry

    def encodes_texts(dpt: str | None) -> bool:
        try:
            DPTRegistry.get(dpt or "").encoder("text")
        except (TypeError, ValueError):
            return False
        return True

    if _type_of_dpt(old)[0] == "STRING" and _type_of_dpt(new)[0] != "STRING":
        return True
    return encodes_texts(old) and not encodes_texts(new)


# Je Adapter-Instanz die laufenden Importe, jeder mit den Gruppenadressen, deren DPT seit
# seinem Beginn ein anderer Import geschrieben hat.
_running_imports: dict[str, list[set[str]]] = {}


@contextmanager
def _running_import(adapter_instance_id: str) -> Iterator[set[str]]:
    """Register an import before it reads; yields the addresses another one overtakes it on (#1313)."""
    overtaken: set[str] = set()
    running = _running_imports.setdefault(adapter_instance_id, [])
    running.append(overtaken)
    try:
        yield overtaken
    finally:
        # Nach Identität entfernen: Leere Mengen sind untereinander gleich
        running[:] = [other for other in running if other is not overtaken]
        if not running:
            del _running_imports[adapter_instance_id]


async def _bulk_import_datapoints(
    records: list[Any],
    adapter_name: str,
    direction: str,
    db: Database,
    now: str,
    update_names: bool = False,
) -> tuple[int, int, int, int, int]:
    """Erstellt DataPoints + KNX-Bindings für alle records in einer DB-Transaktion.

    Bestehende Bindings (gleiche group_address + adapter_instance) behalten, was von
    Hand eingestellt wurde (#1313): Der Import pflegt in der Konfiguration nur
    ``dpt_id``, alle anderen Konfigurationsschlüssel bleiben. ``direction`` gilt nur für
    neue Bindings, der Name wird nur mit ``update_names`` übernommen, Datentyp und
    Einheit folgen nur einem geänderten DPT. Welchen DPT der vorherige Import für ein
    Binding nannte, steht in ``knx_imported_dpts``.

    Returns: (created, updated, skipped_system, skipped_state, kept_dpt) — skipped_system zählt
    die Gruppenadressen, die ein schreibgeschützter System-Datenpunkt (#1370) bereits
    bedient, skipped_state jene, die ein Binding nur als Rückmelde-GA nutzt (#1313).
    Für beide wird kein DataPoint angelegt. kept_dpt zählt die Bindings, deren DPT bleibt,
    weil der DataPoint Texte behält, die sie mit dem neuen nicht übertragen könnten.
    """
    # --- Adapter-Instanz ermitteln ---
    instance_row = await db.fetchone(
        "SELECT id, adapter_type FROM adapter_instances WHERE name=?",
        (adapter_name,),
    )
    if not instance_row:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Adapter-Instanz '{adapter_name}' nicht gefunden",
        )
    adapter_instance_id: str = instance_row["id"]
    adapter_type: str = instance_row["adapter_type"]
    with _running_import(adapter_instance_id) as overtaken:
        return await _import_into_instance(records, adapter_instance_id, adapter_type, direction, db, now, update_names, overtaken)


async def _import_into_instance(
    records: list[Any],
    adapter_instance_id: str,
    adapter_type: str,
    direction: str,
    db: Database,
    now: str,
    update_names: bool,
    overtaken: set[str],
) -> tuple[int, int, int, int, int]:
    """The import of :func:`_bulk_import_datapoints`; ``overtaken`` fills up while it runs."""
    from obs.adapters.knx.dpt_registry import keeps_stored_subtype
    from obs.core.registry import ValueState, _row_to_datapoint, get_registry

    try:
        type_lock: Any = get_registry().external_write_lock
    except RuntimeError:
        type_lock = nullcontext()  # Registry nicht verfügbar (z.B. in Tests)

    # --- Bestehende Bindings laden (group_address → [{binding_id, dp_id}, …]) ---
    # Dazu der DPT, den der vorherige Import für das Binding nannte. Der Katalog
    # (knx_group_addresses) taugt dafür nicht: Er gilt für alle Instanzen und wird auch
    # ohne Objekte importiert.
    existing_rows = await db.fetchall(
        """SELECT ab.id, ab.datapoint_id, ab.config, dp.data_type,
                  imported.address AS imported_address, imported.dpt AS imported_dpt
           FROM adapter_bindings ab LEFT JOIN datapoints dp ON dp.id = ab.datapoint_id
           LEFT JOIN knx_imported_dpts imported ON imported.binding_id = ab.id
           WHERE ab.adapter_instance_id=?
           ORDER BY ab.created_at, ab.rowid""",
        (adapter_instance_id,),
    )
    existing_map: dict[str, list[dict[str, Any]]] = {}
    # A read-only system DataPoint (#1370) may carry a DEST binding to a GA. The
    # import must neither rename it nor turn that binding into one that writes
    # into it, nor add a second DataPoint for the GA OBS itself sends to.
    system_gas: set[str] = set()
    # GAs already served as the state GA of a binding: a DataPoint of their own, which
    # the user may have deleted for that reason, must not come back (#1313).
    state_gas: set[str] = set()
    for row in existing_rows:
        try:
            cfg = json.loads(row["config"])
            ga = try_normalize_ga(cfg.get("group_address"))
            state_ga = try_normalize_ga(cfg.get("state_group_address"))
            if state_ga:
                state_gas.add(state_ga)
            if ga and is_system_datapoint(row["datapoint_id"]):
                system_gas.add(ga)
            elif ga:
                existing_map.setdefault(ga, []).append(
                    {
                        "binding_id": row["id"],
                        "dp_id": row["datapoint_id"],
                        "dpt_id": cfg.get("dpt_id"),
                        # womit der Adapter arbeitet
                        "used_dpt": cfg.get("dpt_id", _default_dpt()),
                        # wie gespeichert, für den Abgleich beim Schreiben
                        "unchanged": (row["id"], cfg.get("group_address"), cfg.get("dpt_id")),
                        "data_type": row["data_type"],
                        # Ein inzwischen verschobenes Binding hat für seine neue GA keinen Vergleichsstand
                        "previous_dpt": row["imported_dpt"] if row["imported_address"] == ga else None,
                    }
                )
        except (json.JSONDecodeError, KeyError):
            pass

    # --- Batch-Listen aufbauen ---
    dp_inserts: list[tuple] = []
    binding_inserts: list[tuple] = []
    # Nur geänderte Spalten schreiben, nie zuvor gelesene Werte zurück: Eine Änderung
    # während des Imports und die Werte einer zweiten GA desselben DataPoints bleiben so
    # erhalten (#1313).
    updated = 0
    name_updates: list[tuple] = []
    type_fills: list[tuple] = []
    dpt_changes: dict[str, _DptChange] = {}  # binding_id → Änderung
    new_dp_ids: list[str] = []  # für Registry-Update
    # (record, binding_id, gespeicherte GA) aller Bindings, für deren GA das Projekt einen DPT nennt
    seen: list[tuple[Any, str, Any]] = []
    # Gruppenadressen, die schon ein System-Datenpunkt bedient (#1370) — übersprungen,
    # aber im Ergebnis ausgewiesen, damit der fehlende DataPoint erklärt ist.
    skipped_system: list[str] = []
    skipped_state: list[str] = []

    base_time = datetime.fromisoformat(now)

    for row_idx, record in enumerate(records):
        # Jede Zeile bekommt einen eindeutigen Timestamp → CSV-Reihenfolge bleibt erhalten
        row_ts = (base_time + timedelta(microseconds=row_idx)).isoformat()

        if record.address in existing_map:
            updated += 1
            if record.dpt:
                seen.extend((record, *existing["unchanged"][:2]) for existing in existing_map[record.address])
            if update_names:
                # Nur der DataPoint des ältesten Bindings: Ein von Hand angelegter zweiter auf
                # derselben GA behält seinen Namen, sonst wären beide nicht zu unterscheiden.
                oldest = existing_map[record.address][0]
                name_updates.append((record.name, row_ts, oldest["dp_id"], *oldest["unchanged"][:2]))
            # Mehrere Bindings auf einer GA (z. B. Lesen und Schreiben getrennt) folgen alle einem
            # neuen DPT. Trägt eines ihn schon, ist er nicht neu und Abweichende sind Absicht —
            # außer der vorherige Import nannte für das Binding nachweislich einen anderen.
            dpt_in_use = any(
                existing["used_dpt"] == record.dpt or keeps_stored_subtype(record.dpt, existing["used_dpt"])
                for existing in existing_map[record.address]
            )
            for existing in existing_map[record.address]:
                stored_dpt = existing["dpt_id"]
                deliberate = stored_dpt and dpt_in_use and existing["previous_dpt"] in (None, record.dpt)
                # Nennt das Projekt den Default, mit dem ein Binding ohne DPT schon arbeitet, ändert sich nichts
                used_dpt = existing["used_dpt"] if record.dpt else stored_dpt
                if record.dpt and record.dpt != used_dpt and not deliberate and not keeps_stored_subtype(record.dpt, used_dpt):
                    dpt_changes[existing["binding_id"]] = _DptChange(
                        record.dpt,
                        row_ts,
                        existing["unchanged"],
                        existing["dp_id"],
                        record.address,
                        used_dpt,
                    )
                elif existing["data_type"] == "UNKNOWN" and _type_of_dpt(used_dpt)[0] != "UNKNOWN":
                    # Beim ersten Import fehlte der DPT oder OBS kannte ihn noch nicht: nachtragen, was fehlt
                    type_fills.append((*_type_of_dpt(used_dpt), row_ts, existing["dp_id"], *existing["unchanged"]))
        elif record.address in system_gas:
            skipped_system.append(record.address)
            continue
        elif record.address in state_gas:
            skipped_state.append(record.address)
            continue
        else:
            data_type, unit = _type_of_dpt(record.dpt)
            dp_id = str(uuid_mod.uuid4())
            mqtt_topic = f"dp/{dp_id}/value"
            dp_inserts.append(
                (
                    dp_id,
                    record.name,
                    data_type,
                    unit,
                    "[]",
                    mqtt_topic,
                    None,
                    1,
                    row_ts,
                    row_ts,
                ),
            )

            config_dict = {"group_address": record.address}
            binding_id = str(uuid_mod.uuid4())
            if record.dpt:
                config_dict["dpt_id"] = record.dpt
                seen.append((record, binding_id, record.address))
            binding_inserts.append(
                (
                    binding_id,
                    dp_id,
                    adapter_type,
                    adapter_instance_id,
                    direction,
                    json.dumps(config_dict),
                    1,
                    now,
                    now,
                ),
            )
            new_dp_ids.append(dp_id)

    # Unter dem Lock, mit dem auch Datentyp und Bindings geändert werden (#1548): Zwischen
    # Prüfung und Schreiben kommt so kein Binding dazu, das den neuen Typ nicht verträgt.
    async with type_lock:
        # Wertzuordnungen und Formeln erst hier lesen: Sie können sich seit dem Lesen der Bindings geändert haben
        stored = {
            row["id"]: row
            for row in await db.fetchall(
                """SELECT id, direction, value_map, value_formula,
                          (SELECT data_type FROM datapoints WHERE id=datapoint_id) AS data_type
                   FROM adapter_bindings WHERE adapter_instance_id=?""",
                (adapter_instance_id,),
            )
        }
        # Inzwischen gelöschte Bindings fallen weg, die übrigen Bedingungen prüft das UPDATE selbst
        dpt_changes = {binding_id: c for binding_id, c in dpt_changes.items() if binding_id in stored}
        type_fills = [t for t in type_fills if t[4] in stored and not _conversion_keeps_type(stored[t[4]], "UNKNOWN", t[6] or _default_dpt())]

        # Hat ein anderer Import eine GA inzwischen geschrieben, gilt dessen Stand, als wäre er
        # nach diesem gelaufen: Bindings und Vergleichsstand müssen vom selben Import stammen.
        dpt_changes = {binding_id: c for binding_id, c in dpt_changes.items() if c.address not in overtaken}

        # Verträgt ein anderes Binding den neuen Datentyp nicht, bleibt der bisherige. Der DPT
        # bleibt nur bei einem rein schreibenden Binding, das mit dem neuen die Texte nicht mehr
        # übertragen könnte. Ein lesendes folgt dem Projekt: Mit dem alten DPT würde es die
        # Telegramme falsch dekodieren.
        rejected = await _rejected_types(db, {(c.dp_id, _type_of_dpt(c.dpt)[0]) for c in dpt_changes.values()} | {(t[3], t[0]) for t in type_fills})
        type_fills = [t for t in type_fills if (t[3], t[0]) not in rejected]
        kept = {
            binding_id: c
            for binding_id, c in dpt_changes.items()
            if (c.dp_id, _type_of_dpt(c.dpt)[0]) in rejected and stored[binding_id]["direction"] == "DEST" and _loses_texts(c.replaced, c.dpt)
        }
        dpt_changes = {binding_id: c for binding_id, c in dpt_changes.items() if binding_id not in kept}

        # Vor dem Schreiben bestimmen: Die Herkunft des Datentyps zeigt sich am bisherigen DPT
        type_updates = (
            await _type_updates(db, adapter_instance_id, {binding_id: c.dpt for binding_id, c in dpt_changes.items()}) if dpt_changes else []
        )

        type_updates = [t for t in type_updates if (t[2], t[0]) not in rejected]

        # Ein fehlender Datentyp muss zu allen aktiven lesenden Bindings passen
        new_dpts = {binding_id: c.dpt for binding_id, c in dpt_changes.items()}
        type_fills = [t for t in type_fills if await _fits_all_readers(db, t[3], t[0], t[4], new_dpts)]
        type_updates = [t for t in type_updates if stored[t[3]]["data_type"] != "UNKNOWN" or await _fits_all_readers(db, t[2], t[0], t[3], new_dpts)]

        # Bleibt der DataPoint aus einem anderen Grund Text, etwa weil ein anderes Binding ihn
        # liefert, behält ein rein schreibendes Binding seinen DPT ebenso.
        new_types = {t[2]: t[0] for t in type_updates}
        for binding_id, c in dpt_changes.items():
            binding = stored[binding_id]
            stays_text = new_types.get(c.dp_id, binding["data_type"]) == "STRING"
            if stays_text and binding["direction"] == "DEST" and _loses_texts(c.replaced, c.dpt):
                kept[binding_id] = c
        dpt_changes = {binding_id: c for binding_id, c in dpt_changes.items() if binding_id not in kept}
        for binding_id, c in kept.items():
            logger.warning("KNX-Import: Binding %s (%s) behält seinen DPT statt %s.", binding_id, c.address, c.dpt)

        # --- Alle DB-Operationen in einer Transaktion ---
        if dp_inserts:
            await db.executemany(
                """INSERT INTO datapoints
                   (id, name, data_type, unit, tags, mqtt_topic, mqtt_alias, persist_value, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                dp_inserts,
            )
        if binding_inserts:
            await db.executemany(
                """INSERT INTO adapter_bindings
                   (id, datapoint_id, adapter_type, adapter_instance_id,
                    direction, config, enabled, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                binding_inserts,
            )
        if name_updates:
            await db.executemany(
                """UPDATE datapoints SET name=?, updated_at=? WHERE id=?
                   AND EXISTS (SELECT 1 FROM adapter_bindings WHERE id=? AND json_extract(config, '$.group_address') IS ?)""",
                name_updates,
            )
        if type_fills:
            await db.executemany(
                f"""UPDATE datapoints SET data_type=?, unit=COALESCE(NULLIF(unit, ''), ?), updated_at=?
                   WHERE id=? AND data_type='UNKNOWN' AND {_BINDING_STILL_THERE_SQL}""",
                type_fills,
            )
        if dpt_changes:
            await db.executemany(
                f"UPDATE adapter_bindings SET config=json_set(config, '$.dpt_id', ?), updated_at=? WHERE id=? AND {_BINDING_UNCHANGED_SQL}",
                [(c.dpt, c.row_ts, *c.unchanged) for c in dpt_changes.values()],
            )
        if type_updates:
            # Nach den Bindings: Der Datentyp folgt nur einem DPT, der dort auch angekommen ist
            await db.executemany(
                f"UPDATE datapoints SET data_type=?, unit=?, updated_at=? WHERE id=? AND {_BINDING_STILL_THERE_SQL}",
                [
                    (data_type, unit, c.row_ts, dp_id, binding_id, c.unchanged[1], c.dpt)
                    for data_type, unit, dp_id, binding_id in type_updates
                    for c in (dpt_changes[binding_id],)
                ],
            )
        # Eine GA ohne DPT im Projekt lässt den zuletzt genannten stehen, ebenso ein nicht
        # übernommener DPT: Der nächste Import versucht es damit erneut. Ein inzwischen
        # verschobenes oder gelöschtes Binding bekommt keinen.
        remembered = [(record.address, record.dpt, binding_id, address) for record, binding_id, address in seen if binding_id not in kept]
        remembered = [entry for entry in remembered if entry[0] not in overtaken]
        await db.executemany(
            """INSERT INTO knx_imported_dpts (binding_id, address, dpt)
               SELECT id, ?, ? FROM adapter_bindings WHERE id=? AND json_extract(config, '$.group_address') IS ?
               ON CONFLICT(binding_id) DO UPDATE SET address=excluded.address, dpt=excluded.dpt""",
            remembered,
        )
        await db.commit()
        for other in _running_imports[adapter_instance_id]:
            if other is not overtaken:
                other.update(entry[0] for entry in remembered)

    # --- In-Memory Registry aktualisieren (neue + aktualisierte DataPoints) ---
    updated_dp_ids = list({t[2] for t in (*name_updates, *type_updates)} | {t[3] for t in type_fills})
    all_registry_ids = new_dp_ids + updated_dp_ids
    if all_registry_ids:
        try:
            reg = get_registry()
            rows = await db.fetchall(
                f"SELECT * FROM datapoints WHERE id IN ({','.join('?' * len(all_registry_ids))})",
                all_registry_ids,
            )
            for row in rows:
                dp = _row_to_datapoint(row)
                reg._points[dp.id] = dp
                if dp.id not in reg._values:
                    reg._values[dp.id] = ValueState()
        except RuntimeError:
            pass  # Registry nicht verfügbar (z.B. in Tests) — kein Fehler

    # --- Adapter-Instanz neu laden ---
    try:
        from obs.adapters.registry import reload_instance_bindings

        await reload_instance_bindings(adapter_instance_id, db)
    except Exception:
        # Best-effort live reload — the DB write already succeeded, so a failure
        # here (adapter not loaded, transient I/O) must not fail the import.
        logger.exception("Adapter-Instanz %s konnte nicht neu geladen werden", adapter_instance_id)

    if skipped_system:
        logger.warning(
            "KNX-Import: %d Gruppenadresse(n) übersprungen — bereits von einem System-Datenpunkt bedient (#1370): %s",
            len(skipped_system),
            ", ".join(sorted(skipped_system)),
        )
    if skipped_state:
        logger.info(
            "KNX-Import: %d Gruppenadresse(n) ohne eigenen DataPoint — bereits als Rückmelde-GA verwendet (#1313): %s",
            len(skipped_state),
            ", ".join(sorted(skipped_state)),
        )
    return len(dp_inserts), updated, len(skipped_system), len(skipped_state), len(kept)


async def _knx_device_schema_ready(db: Database) -> bool:
    row = await db.fetchone(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knx_devices'",
    )
    return row is not None


def _device_out_from_row(row: Any) -> KnxDeviceOut:
    return KnxDeviceOut(
        pa=row["pa"],
        name=row["name"] or "",
        manufacturer=row["manufacturer"] or "",
        order_number=row["order_number"] or "",
        app_ref=row["app_ref"] or "",
        imported_at=row["imported_at"],
    )


def _principal_from_dependency(value: Principal | str) -> Principal:
    if isinstance(value, Principal):
        return value
    return Principal(
        subject=value,
        type="api_key" if value.startswith("api_key:") else "user",
        is_admin=value == "admin",
    )


def _is_admin_principal(principal: Principal) -> bool:
    return principal.type == "user" and principal.is_admin


def _parse_binding_group_addresses(config: str | None) -> list[str]:
    if not config:
        return []
    try:
        parsed = json.loads(config)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, dict):
        return []
    addresses: list[str] = []
    for key in ("group_address", "state_group_address"):
        value = try_normalize_ga(parsed.get(key))
        if value:
            addresses.append(value)
    return addresses


async def _authorized_knx_group_addresses(
    db: Database,
    principal: Principal,
    group_addresses: list[str],
) -> set[str]:
    ordered_addresses = list(dict.fromkeys(group_addresses))
    if not ordered_addresses:
        return set()
    if _is_admin_principal(principal):
        return set(ordered_addresses)

    rows = await db.fetchall(
        """SELECT ab.datapoint_id, ab.config
           FROM adapter_bindings ab
           LEFT JOIN adapter_instances ai ON ai.id = ab.adapter_instance_id
           WHERE UPPER(ab.adapter_type) = 'KNX'
             AND ab.enabled = 1
             AND (ab.adapter_instance_id IS NULL OR ai.enabled = 1)""",
    )
    datapoints_by_ga: dict[str, list[str]] = {ga: [] for ga in ordered_addresses}
    wanted = set(ordered_addresses)
    for row in rows:
        for ga in _parse_binding_group_addresses(row["config"]):
            if ga in wanted:
                datapoints_by_ga.setdefault(ga, []).append(row["datapoint_id"])

    candidate_dp_ids = list(dict.fromkeys(dp_id for dp_ids in datapoints_by_ga.values() for dp_id in dp_ids))
    allowed_dp_ids = set(
        await filter_authorized_datapoints(
            db,
            principal,
            candidate_dp_ids,
            action=AuthzAction.READ,
        )
    )
    return {ga for ga, dp_ids in datapoints_by_ga.items() if any(dp_id in allowed_dp_ids for dp_id in dp_ids)}


async def _authorized_knx_device_scope(
    db: Database,
    principal: Principal,
) -> tuple[set[str], set[str]]:
    rows = await db.fetchall(
        """SELECT DISTINCT co.device_id, l.ga_address
           FROM knx_comm_objects co
           JOIN knx_co_ga_links l ON l.comm_object_id = co.id
           WHERE l.ga_address IS NOT NULL""",
    )
    if not rows:
        return set(), set()

    allowed_ga_addresses = await _authorized_knx_group_addresses(
        db,
        principal,
        [row["ga_address"] for row in rows],
    )
    allowed_device_ids = {row["device_id"] for row in rows if row["ga_address"] in allowed_ga_addresses}
    return allowed_device_ids, allowed_ga_addresses


def _parse_hierarchy_node_filter(value: str) -> list[str]:
    if not isinstance(value, str):
        return []
    if not value:
        return []
    node_ids: list[str] = []
    seen: set[str] = set()
    for raw in value.split(","):
        node_id = raw.strip()
        if not node_id or node_id in seen:
            continue
        seen.add(node_id)
        node_ids.append(node_id)
    return node_ids


async def _load_device_hierarchy_links(
    db: Database, device_ids: list[str], principal: Principal | None = None
) -> dict[str, list[KnxHierarchyLinkOut]]:
    if not device_ids:
        return {}
    placeholders = ",".join("?" * len(device_ids))
    rows = await db.fetchall(
        f"""SELECT
               hdl.device_id,
               hn.id AS node_id,
               hn.name AS node_name,
               ht.id AS tree_id,
               ht.name AS tree_name,
               ht.display_depth
           FROM hierarchy_device_links hdl
           JOIN hierarchy_nodes hn ON hn.id = hdl.node_id
           JOIN hierarchy_trees ht ON ht.id = hn.tree_id
           WHERE hdl.device_id IN ({placeholders})
           ORDER BY ht.name, hn.name""",
        device_ids,
    )
    if principal is not None and not _is_admin_principal(principal):
        link_node_ids = list(dict.fromkeys(row["node_id"] for row in rows))
        allowed_node_ids = set(await filter_authorized_hierarchy_nodes(db, principal, link_node_ids, action=AuthzAction.READ))
        rows = [row for row in rows if row["node_id"] in allowed_node_ids]
    node_ids = list(dict.fromkeys(row["node_id"] for row in rows))
    node_paths: dict[str, list[str]] = {}
    if node_ids:
        path_placeholders = ",".join("?" * len(node_ids))
        path_rows = await db.fetchall(
            f"""WITH RECURSIVE anc(leaf_id, cur_id, cur_name, cur_parent, depth) AS (
                   SELECT id, id, name, parent_id, 0 FROM hierarchy_nodes WHERE id IN ({path_placeholders})
                   UNION ALL
                   SELECT a.leaf_id, hn2.id, hn2.name, hn2.parent_id, a.depth + 1
                   FROM anc a JOIN hierarchy_nodes hn2 ON hn2.id = a.cur_parent
                   WHERE a.cur_parent IS NOT NULL
               )
               SELECT leaf_id, cur_name
               FROM anc
               WHERE depth > 0
               ORDER BY leaf_id, depth DESC""",
            node_ids,
        )
        for row in path_rows:
            node_paths.setdefault(row["leaf_id"], []).append(row["cur_name"])

    out: dict[str, list[KnxHierarchyLinkOut]] = {device_id: [] for device_id in device_ids}
    for row in rows:
        out.setdefault(row["device_id"], []).append(
            KnxHierarchyLinkOut(
                tree_id=row["tree_id"],
                tree_name=row["tree_name"],
                node_id=row["node_id"],
                node_name=row["node_name"],
                node_path=node_paths.get(row["node_id"], []),
                display_depth=row["display_depth"] if row["display_depth"] is not None else 0,
            )
        )
    return out


def _with_hierarchy_links(device: KnxDeviceOut, links: list[KnxHierarchyLinkOut] | None) -> KnxDeviceOut:
    payload = device.model_dump()
    payload["hierarchy_links"] = links or []
    return KnxDeviceOut(**payload)


async def _filter_device_hierarchy_links(
    db: Database,
    principal: Principal,
    links_by_device_id: dict[str, list[KnxHierarchyLinkOut]],
) -> dict[str, list[KnxHierarchyLinkOut]]:
    if _is_admin_principal(principal):
        return links_by_device_id
    node_ids = list(dict.fromkeys(link.node_id for links in links_by_device_id.values() for link in links))
    allowed_node_ids = set(await filter_authorized_hierarchy_nodes(db, principal, node_ids, action=AuthzAction.READ))
    return {device_id: [link for link in links if link.node_id in allowed_node_ids] for device_id, links in links_by_device_id.items()}


async def _import_knx_devices_and_comm_objects(
    *,
    file_bytes: bytes,
    password: str | None,
    db: Database,
    now: str,
) -> tuple[int, int]:
    """Import devices + comm objects from .knxproj into V34 schema.

    The import is intentionally tolerant: when device parsing fails we keep the
    existing GA/location/function/trade import path functional.
    """
    if not await _knx_device_schema_ready(db):
        return 0, 0

    # Offload the blocking XKNXProj parse (writes a temp file + parses the ZIP)
    # to a thread, like the GA/location/trade parsers, so large imports don't
    # stall the event loop.
    devices, comm_objects, co_ga_links = await run_in_threadpool(parse_knxproj_devices, file_bytes, password)

    # Own both DB locks before the snapshot; a legacy SAVEPOINT alone can
    # deadlock against concurrent value persistence when the import reads again.
    async with db.transaction():
        await db.execute("SAVEPOINT knx_device_snapshot")
        try:
            existing_hierarchy_links = await db.fetchall("SELECT node_id, device_id FROM hierarchy_device_links")
            # Keep the latest project snapshot deterministic: tables mirror the current
            # imported .knxproj payload.
            await db.execute("DELETE FROM knx_co_ga_links")
            await db.execute("DELETE FROM knx_comm_objects")
            await db.execute("DELETE FROM knx_space_device_links")
            await db.execute("DELETE FROM knx_devices")

            if devices:
                await db.executemany(
                    """INSERT INTO knx_devices
                           (id, individual_address, name, description, product_name, product_refid, hardware2program_refid, imported_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            d.identifier,
                            d.individual_address,
                            d.name,
                            d.description,
                            d.manufacturer_name,
                            d.order_number,
                            d.application or "",
                            now,
                        )
                        for d in devices
                        if d.identifier and d.individual_address
                    ],
                )

                imported_device_ids = {d.identifier for d in devices if d.identifier and d.individual_address}
                preserved_hierarchy_links = [
                    (str(uuid_mod.uuid4()), row["node_id"], row["device_id"], now)
                    for row in existing_hierarchy_links
                    if row["device_id"] in imported_device_ids
                ]
                if preserved_hierarchy_links:
                    await db.executemany(
                        "INSERT OR IGNORE INTO hierarchy_device_links (id, node_id, device_id, created_at) VALUES (?, ?, ?, ?)",
                        preserved_hierarchy_links,
                    )

                device_space_links = [
                    (d.space_id, d.identifier) for d in devices if d.space_id and d.identifier and d.identifier in imported_device_ids
                ]
                if device_space_links:
                    space_ids = list(dict.fromkeys(space_id for space_id, _ in device_space_links if space_id))
                    placeholders = ",".join("?" * len(space_ids))
                    existing_space_rows = await db.fetchall(
                        f"SELECT id FROM knx_locations WHERE id IN ({placeholders})",
                        space_ids,
                    )
                    existing_space_ids = {row["id"] for row in existing_space_rows}
                    space_link_rows = [(space_id, device_id) for space_id, device_id in device_space_links if space_id in existing_space_ids]
                    if space_link_rows:
                        await db.executemany(
                            "INSERT OR IGNORE INTO knx_space_device_links (space_id, device_id) VALUES (?, ?)",
                            space_link_rows,
                        )

            device_id_by_pa = {d.individual_address: d.identifier for d in devices if d.individual_address and d.identifier}
            imported_comm_ids: set[str] = set()
            comm_rows: list[tuple[str, str, str, str, str, str, str, str]] = []
            for co in comm_objects:
                if not co.identifier:
                    continue
                device_id = device_id_by_pa.get(co.device_address)
                if not device_id:
                    continue
                imported_comm_ids.add(co.identifier)
                comm_rows.append(
                    (
                        co.identifier,
                        device_id,
                        str(co.number),
                        co.name,
                        co.text,
                        co.function_text,
                        ",".join(co.dpts),
                        now,
                    )
                )

            if comm_rows:
                await db.executemany(
                    """INSERT INTO knx_comm_objects
                           (id, device_id, number, name, text, function_text, datapoint_type, imported_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    comm_rows,
                )

            link_rows: list[tuple[str, str]] = []
            for link in co_ga_links:
                if link.comm_object_id in imported_comm_ids and link.ga_address:
                    link_rows.append((link.comm_object_id, link.ga_address))

            if link_rows:
                # Ensure FK target exists even if a downstream tool inserted links first.
                await db.executemany(
                    "INSERT OR IGNORE INTO knx_group_addresses (address) VALUES (?)",
                    [(ga,) for _, ga in link_rows],
                )
                await db.executemany(
                    "INSERT OR IGNORE INTO knx_co_ga_links (comm_object_id, ga_address) VALUES (?, ?)",
                    link_rows,
                )
            await db.execute("RELEASE SAVEPOINT knx_device_snapshot")
        except Exception:
            await db.execute("ROLLBACK TO SAVEPOINT knx_device_snapshot")
            await db.execute("RELEASE SAVEPOINT knx_device_snapshot")
            raise

    return len(devices), len(comm_rows)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


def _normalize_hierarchy_modes(raw_modes: list[str] | None) -> list[str]:
    if not raw_modes or not isinstance(raw_modes, list):
        return []

    modes: list[str] = []
    for raw in raw_modes:
        for part in raw.split(","):
            mode = part.strip().lower()
            if mode:
                modes.append(mode)

    invalid = sorted({mode for mode in modes if mode not in _HIERARCHY_MODE_NAMES})
    if invalid:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "hierarchy_modes muss einen oder mehrere dieser Werte enthalten: groups, mid, flat, buildings, trades",
        )

    deduped: list[str] = []
    seen: set[str] = set()
    for mode in modes:
        if mode in seen:
            continue
        seen.add(mode)
        deduped.append(mode)
    return deduped


async def _create_requested_hierarchies(
    db: Database,
    modes: list[str],
    *,
    auto_link: bool,
    replace_existing: bool,
    group_addresses: list[str] | None = None,
    unavailable_messages: dict[str, str] | None = None,
) -> list[HierarchyImportResult]:
    results: list[HierarchyImportResult] = []
    unavailable_messages = unavailable_messages or {}
    for mode in modes:
        tree_name = _HIERARCHY_MODE_NAMES[mode]
        if mode in unavailable_messages:
            results.append(
                HierarchyImportResult(
                    mode=mode,
                    status="failed",
                    tree_name=tree_name,
                    message=unavailable_messages[mode],
                )
            )
            continue
        try:
            created = await create_ets_hierarchy(
                db,
                EtsImportRequest(
                    tree_name=tree_name,
                    mode=mode,
                    auto_link=auto_link,
                    replace_existing=replace_existing,
                    group_addresses=group_addresses if mode in ("groups", "mid", "flat") else None,
                ),
            )
        except HTTPException as exc:
            message = str(exc.detail)
            results.append(
                HierarchyImportResult(
                    mode=mode,
                    status="failed",
                    tree_name=tree_name,
                    message=message,
                )
            )
            continue
        except Exception as exc:
            logger.exception("ETS-Hierarchieimport fuer Modus '%s' fehlgeschlagen", mode)
            results.append(
                HierarchyImportResult(
                    mode=mode,
                    status="failed",
                    tree_name=tree_name,
                    message=f"Hierarchieimport fehlgeschlagen: {exc}",
                )
            )
            continue

        results.append(
            HierarchyImportResult(
                mode=mode,
                status="created",
                tree_id=created.tree_id,
                tree_name=created.tree_name,
                nodes_created=created.nodes_created,
                links_created=created.links_created,
                trees_replaced=created.trees_replaced,
                message=created.message,
            )
        )
    return results


@router.post(
    "/import",
    response_model=ImportResult,
    dependencies=[Depends(contract_audit("POST", "/api/v1/knxproj/import"))],
)
async def import_knxproj_file(
    file: UploadFile = File(...),
    request: Request = None,
    password: str | None = Form(None),
    adapter_name: str | None = Query(
        None,
        description="Adapter-Instanzname — wenn angegeben, werden DataPoints und Bindings angelegt",
    ),
    direction: str = Query(
        "SOURCE", pattern="^(SOURCE|DEST|BOTH)$", description="Verknüpfungsrichtung neu angelegter Bindings; bestehende behalten ihre"
    ),
    update_names: bool = Query(
        False,
        description="Namen bestehender DataPoints aus dem Projekt übernehmen; ohne diese Option bleiben sie unverändert",
    ),
    hierarchy_modes: list[str] | None = Query(
        None,
        description="Optional: ETS-Hierarchien direkt miterzeugen. Mehrfach oder kommasepariert: groups, mid, flat, buildings, trades",
    ),
    hierarchy_auto_link: bool = Query(
        True,
        description="DataPoints automatisch mit ETS-Gebäude-/Gewerke-Hierarchien verknüpfen, wenn adapter_name DataPoints/Bindings erzeugt",
    ),
    hierarchy_replace_existing: bool = Query(
        True,
        description="Bestehende automatisch erzeugte ETS-Hierarchien desselben Modus vor der Neuerzeugung ersetzen",
    ),
    _user: str = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> ImportResult:
    """.knxproj Datei hochladen und Gruppenadressen in die DB importieren.
    Bestehende Einträge werden mit UPSERT-Semantik aktualisiert.

    Mit adapter_name: zusätzlich DataPoints + KNX-Bindings anlegen.
    Ein Reimport behält von Hand gesetzte Einstellungen bestehender DataPoints und
    Bindings (#1313), siehe _bulk_import_datapoints.
    """
    if not file.filename or not file.filename.lower().endswith(".knxproj"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Nur .knxproj Dateien werden akzeptiert",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Datei ist leer")

    requested_hierarchy_modes = _normalize_hierarchy_modes(hierarchy_modes)
    auto_link_requested = hierarchy_auto_link if isinstance(hierarchy_auto_link, bool) else True
    replace_existing_requested = hierarchy_replace_existing if isinstance(hierarchy_replace_existing, bool) else True
    pwd = password or None

    # Parse GAs and locations in parallel — large files can take 10+ s each,
    # parallel execution halves the wall time and keeps the event loop free.
    async def _safe_parse_locations() -> tuple:
        try:
            loc_records, fn_records = await run_in_threadpool(parse_knxproj_locations, content, pwd)
            return loc_records, fn_records, True
        except Exception:
            logger.exception("Gebäude/Gewerke-Import fehlgeschlagen (wird ignoriert)")
            return [], [], False

    try:
        (records, group_address_style), (loc_records, fn_records, locations_parse_ok) = await asyncio.gather(
            run_in_threadpool(parse_knxproj_with_style, content, pwd),
            _safe_parse_locations(),
        )
    except ValueError as e:
        msg = str(e)
        code = "INVALID_PASSWORD" if ("passwort" in msg.lower() or "verschl" in msg.lower()) else "PARSE_ERROR"
        logger.warning("Fehler beim Parsen der .knxproj-Datei", exc_info=True)
        detail = (
            "Die .knxproj-Datei konnte nicht verarbeitet werden. Bitte prüfe Datei und Passwort."
            if code == "INVALID_PASSWORD"
            else "Die .knxproj-Datei konnte nicht verarbeitet werden."
        )
        if request is not None:
            set_contract_audit_outcome(request, AuditOutcome.FAILED)
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": detail, "error_code": code})
    except Exception:
        logger.exception("Unerwarteter Fehler beim Parsen der .knxproj-Datei")
        if request is not None:
            set_contract_audit_outcome(request, AuditOutcome.FAILED)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Unerwarteter Fehler beim Parsen.", "error_code": "PARSE_ERROR"},
        )

    if not records:
        if request is not None:
            set_contract_audit_outcome(request, AuditOutcome.FAILED)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": (
                    "Keine Gruppenadressen gefunden. "
                    "Bitte prüfe ob du das richtige ETS-Projekt exportiert hast: "
                    "In ETS unter 'Datei → Speichern unter' oder 'Projekt exportieren'. "
                    "Eine Produktdatenbank (nur M-XXXX/ Ordner) enthält keine Gruppenadressen."
                ),
                "error_code": "NO_GROUP_ADDRESSES",
            },
        )

    now = datetime.now(UTC).isoformat()

    await db.executemany(
        """INSERT INTO knx_group_addresses
               (address, name, description, dpt, main_group_name, mid_group_name, imported_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(address) DO UPDATE SET
               name            = excluded.name,
               description     = excluded.description,
               dpt             = excluded.dpt,
               main_group_name = excluded.main_group_name,
               mid_group_name  = excluded.mid_group_name,
               imported_at     = excluded.imported_at""",
        [(r.address, r.name, r.description, r.dpt, r.main_group_name, r.mid_group_name, now) for r in records],
    )
    # Gruppenadressstil des zuletzt importierten Projekts (#1296)
    await _save_group_address_style(db, group_address_style)
    await db.commit()

    # Import Gebäude/Gewerke structure — already parsed in parallel above
    locations_count = 0
    functions_count = 0
    try:
        if locations_parse_ok:
            await db.execute_and_commit("DELETE FROM knx_function_ga_links")
            await db.execute_and_commit("DELETE FROM knx_functions")
        if loc_records:
            await db.execute_and_commit("DELETE FROM knx_locations")
            await db.executemany(
                """INSERT INTO knx_locations (id, parent_id, name, space_type, sort_order, imported_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(r.identifier, r.parent_id, r.name, r.space_type, r.sort_order, now) for r in loc_records],
            )
            await db.commit()
            locations_count = len(loc_records)

        if fn_records:
            await db.executemany(
                """INSERT INTO knx_functions (id, space_id, name, usage_text, imported_at)
                   VALUES (?, ?, ?, ?, ?)""",
                [(r.identifier, r.space_id, r.name, r.usage_text, now) for r in fn_records],
            )
            ga_links = [(r.identifier, addr) for r in fn_records for addr in r.ga_addresses]
            if ga_links:
                await db.executemany(
                    "INSERT OR IGNORE INTO knx_function_ga_links (function_id, ga_address) VALUES (?, ?)",
                    ga_links,
                )
            await db.commit()
            functions_count = len(fn_records)
    except Exception:
        # Discard any partial inserts so they can't be made durable by a later commit.
        await db.rollback()
        logger.exception("Gebäude/Gewerke-Import fehlgeschlagen (wird ignoriert)")

    # Import Trades (Gewerke) — direct ZIP/XML parsing; password forwarded for protected files
    trades_count = 0
    try:
        trade_records = await run_in_threadpool(parse_knxproj_trades, content, pwd)
        if trade_records:
            await db.execute_and_commit("DELETE FROM knx_trades")
            await db.executemany(
                "INSERT INTO knx_trades (id, name, parent_id, sort_order, imported_at) VALUES (?, ?, ?, ?, ?)",
                [(r.identifier, r.name, r.parent_id, r.sort_order, now) for r in trade_records],
            )
            await db.commit()
            trades_count = len(trade_records)

            # Link functions to their trade:
            # Primary: XML DeviceInstanceRef.Links (exact function ID match)
            # Fallback: usage_text case-insensitive match against trade name
            fn_to_trade: dict[str, str] = {}
            for tr in trade_records:
                for fn_id in tr.function_ids:
                    fn_to_trade[fn_id] = tr.identifier

            if fn_to_trade:
                await db.executemany(
                    "UPDATE knx_functions SET trade_id = ? WHERE id = ?",
                    [(trade_id, fn_id) for fn_id, trade_id in fn_to_trade.items()],
                )
                await db.commit()
            else:
                # Fallback: match usage_text to trade name (works for German projects)
                trade_name_map = {tr.name.lower().strip(): tr.identifier for tr in trade_records}
                fn_rows = await db.fetchall("SELECT id, usage_text FROM knx_functions WHERE trade_id IS NULL")
                updates = []
                for fn in fn_rows:
                    usage = (fn["usage_text"] or "").lower().strip()
                    if usage and usage in trade_name_map:
                        updates.append((trade_name_map[usage], fn["id"]))
                if updates:
                    await db.executemany(
                        "UPDATE knx_functions SET trade_id = ? WHERE id = ?",
                        updates,
                    )
                    await db.commit()
    except Exception:
        # Discard any partial inserts so they can't be made durable by a later commit.
        await db.rollback()
        logger.exception("Trades-Import fehlgeschlagen (wird ignoriert)")

    # Import Device Model (V34/V35) — optional and backward compatible.
    # On failure roll back the partial device snapshot so the GA/location/trade
    # import path stays intact and the subsequent adapter import can still commit.
    try:
        await _import_knx_devices_and_comm_objects(file_bytes=content, password=pwd, db=db, now=now)
    except Exception:
        await db.rollback()
        logger.exception("KNX-Geräteimport fehlgeschlagen (wird ignoriert)")

    created = 0
    updated = 0
    skipped_system = 0
    skipped_state = 0
    kept_dpt = 0
    if adapter_name:
        # Mit Adapter: DataPoints + Bindings bulk anlegen
        created, updated, skipped_system, skipped_state, kept_dpt = await _bulk_import_datapoints(
            records,
            adapter_name,
            direction,
            db,
            now,
            # Direkte Aufrufer (Tests) lassen den Query-Default unaufgelöst
            update_names=update_names is True,
        )

    hierarchy_results = await _create_requested_hierarchies(
        db,
        requested_hierarchy_modes,
        auto_link=auto_link_requested and bool(adapter_name),
        replace_existing=replace_existing_requested,
        group_addresses=[r.address for r in records],
        unavailable_messages={
            **(
                {"buildings": ("Keine Gebäude-Daten aus dieser .knxproj importiert. Der buildings-Hierarchieimport wurde übersprungen.")}
                if locations_count == 0
                else {}
            ),
            **(
                {"trades": ("Keine Gewerke-Daten aus dieser .knxproj importiert. Der Gewerke-Hierarchieimport wurde übersprungen.")}
                if trades_count == 0
                else {}
            ),
        },
    )

    msg = f"{len(records)} Gruppenadressen importiert"
    extra = []
    if locations_count:
        extra.append(f"{locations_count} Räume/Gebäude")
    if trades_count:
        extra.append(f"{trades_count} Gewerke")
    if adapter_name:
        extra.append(f"{created} DataPoints neu erstellt")
        extra.append(f"{updated} aktualisiert")
        if skipped_system:
            extra.append(f"{skipped_system} übersprungen (bereits von einem System-Datenpunkt bedient)")
        if skipped_state:
            extra.append(f"{skipped_state} ohne eigenen DataPoint (bereits als Rückmelde-GA verwendet)")
        if kept_dpt:
            extra.append(f"{kept_dpt} mit bisherigem DPT (der neue könnte die Texte des Objekts nicht übertragen)")
    created_hierarchies = [result for result in hierarchy_results if result.status == "created"]
    failed_hierarchies = [result for result in hierarchy_results if result.status != "created"]
    if created_hierarchies:
        extra.append(f"{len(created_hierarchies)} Hierarchien erstellt")
    if failed_hierarchies:
        extra.append(f"{len(failed_hierarchies)} Hierarchien nicht erstellt")
    if extra:
        msg += ", " + ", ".join(extra)

    result = ImportResult(
        imported=len(records),
        created=created,
        updated=updated,
        skipped_system=skipped_system,
        skipped_state=skipped_state,
        kept_dpt=kept_dpt,
        locations=locations_count,
        functions=functions_count,
        trades=trades_count,
        hierarchies=hierarchy_results,
        group_address_style=group_address_style,
        message=msg,
    )
    if request is not None:
        set_contract_audit_summary(
            request,
            resource_count=result.imported + result.created + result.updated,
            payload={
                "group_addresses": sorted(record.address for record in records),
                "hierarchy_modes": sorted(requested_hierarchy_modes),
            },
        )
    return result


@router.get("/devices", response_model=KnxDevicePage)
async def list_knx_devices(
    q: str = Query("", description="Suche in PA, Name, Hersteller, Bestellnummer und App-Ref"),
    manufacturer: str = Query("", description="Hersteller (Teilstring, case-insensitive)"),
    order_number: str = Query("", description="Bestellnummer (Teilstring, case-insensitive)"),
    hierarchy_node_id: str = Query("", description="Kommagetrennte Hierarchie-Knoten-IDs zur Gerätefilterung"),
    room: str = Query("", description="Optionaler Raumfilter (noch ohne Wirkung)"),
    trade: str = Query("", description="Optionaler Gewerkefilter (noch ohne Wirkung)"),
    page: int = Query(0, ge=0),
    size: int = Query(50, ge=1, le=500),
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> KnxDevicePage:
    # room/trade are intentionally accepted already so the API surface stays
    # stable while deeper room/trade joins are introduced in follow-up issues.
    _ = room, trade

    if not await _knx_device_schema_ready(db):
        return KnxDevicePage(items=[], total=0, page=page, size=size, pages=1)

    principal = _principal_from_dependency(_user)
    where: list[str] = []
    params: list[Any] = []
    if not _is_admin_principal(principal):
        allowed_device_ids, _ = await _authorized_knx_device_scope(db, principal)
        if not allowed_device_ids:
            return KnxDevicePage(items=[], total=0, page=page, size=size, pages=1)
        where.append(f"id IN ({','.join('?' for _ in allowed_device_ids)})")
        params.extend(sorted(allowed_device_ids))

    if q:
        like = f"%{q.lower()}%"
        where.append(
            """(
                lower(individual_address) LIKE ?
                OR lower(name) LIKE ?
                OR lower(product_name) LIKE ?
                OR lower(product_refid) LIKE ?
                OR lower(hardware2program_refid) LIKE ?
            )"""
        )
        params.extend([like, like, like, like, like])
    if manufacturer:
        where.append("lower(product_name) LIKE ?")
        params.append(f"%{manufacturer.lower()}%")
    if order_number:
        where.append("lower(product_refid) LIKE ?")
        params.append(f"%{order_number.lower()}%")

    hierarchy_node_ids = _parse_hierarchy_node_filter(hierarchy_node_id)
    if hierarchy_node_ids and not _is_admin_principal(principal):
        hierarchy_node_ids = await filter_authorized_hierarchy_nodes(db, principal, hierarchy_node_ids, action=AuthzAction.READ)
        if not hierarchy_node_ids:
            return KnxDevicePage(items=[], total=0, page=page, size=size, pages=1)
    if hierarchy_node_ids:
        placeholders = ",".join("?" * len(hierarchy_node_ids))
        where.append(
            f"""id IN (
                WITH RECURSIVE selected_hierarchy_nodes(id) AS (
                    SELECT id
                    FROM hierarchy_nodes
                    WHERE id IN ({placeholders})
                    UNION ALL
                    SELECT child.id
                    FROM hierarchy_nodes child
                    JOIN selected_hierarchy_nodes selected ON child.parent_id = selected.id
                )
                SELECT hdl.device_id
                FROM hierarchy_device_links hdl
                JOIN selected_hierarchy_nodes selected ON selected.id = hdl.node_id
            )"""
        )
        params.extend(hierarchy_node_ids)

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    count_row = await db.fetchone(
        f"SELECT COUNT(*) AS n FROM knx_devices {where_sql}",
        tuple(params),
    )
    total = count_row["n"] if count_row else 0

    rows = await db.fetchall(
        f"""SELECT
                id,
                individual_address AS pa,
                name,
                product_name AS manufacturer,
                product_refid AS order_number,
                hardware2program_refid AS app_ref,
                imported_at
            FROM knx_devices
            {where_sql}
            ORDER BY {pa_order_by_sql("individual_address")}
            LIMIT ? OFFSET ?""",
        (*params, size, page * size),
    )
    pages = max(1, (total + size - 1) // size)
    device_ids = [row["id"] for row in rows]
    links_by_device_id = await _load_device_hierarchy_links(db, device_ids)
    links_by_device_id = await _filter_device_hierarchy_links(db, principal, links_by_device_id)
    return KnxDevicePage(
        items=[_with_hierarchy_links(_device_out_from_row(row), links_by_device_id.get(row["id"])) for row in rows],
        total=total,
        page=page,
        size=size,
        pages=pages,
    )


@router.get("/devices/{pa}", response_model=KnxDeviceDetailOut)
async def get_knx_device(
    pa: str,
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> KnxDeviceDetailOut:
    if not await _knx_device_schema_ready(db):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"KNX Gerät {pa} nicht gefunden")

    principal = _principal_from_dependency(_user)
    allowed_ga_addresses: set[str] | None = None
    allowed_device_ids: set[str] | None = None
    if not _is_admin_principal(principal):
        allowed_device_ids, allowed_ga_addresses = await _authorized_knx_device_scope(db, principal)

    device_row = await db.fetchone(
        """SELECT
               id,
               individual_address AS pa,
               name,
               product_name AS manufacturer,
               product_refid AS order_number,
               hardware2program_refid AS app_ref,
               imported_at
           FROM knx_devices
           WHERE individual_address = ?""",
        (pa,),
    )
    if not device_row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"KNX Gerät {pa} nicht gefunden")
    if allowed_device_ids is not None and device_row["id"] not in allowed_device_ids:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"KNX Gerät {pa} nicht gefunden")

    co_rows = await db.fetchall(
        f"""SELECT
               co.id,
               co.number,
               co.name,
               co.datapoint_type,
               l.ga_address
           FROM knx_comm_objects co
           LEFT JOIN knx_co_ga_links l ON l.comm_object_id = co.id
           WHERE co.device_id = ?
           ORDER BY CAST(co.number AS INTEGER), co.id, {ga_order_by_sql("l.ga_address")}""",
        (device_row["id"],),
    )

    by_id: dict[str, KnxCommObjectOut] = {}
    for row in co_rows:
        ga = row["ga_address"]
        if allowed_ga_addresses is not None and ga not in allowed_ga_addresses:
            continue
        co_id = row["id"]
        if co_id not in by_id:
            by_id[co_id] = KnxCommObjectOut(
                id=co_id,
                number=row["number"] or "",
                name=row["name"] or "",
                datapoint_type=row["datapoint_type"] or "",
                ga_addresses=[],
            )
        if ga:
            by_id[co_id].ga_addresses.append(ga)

    datapoint_context = await build_device_datapoints_context(pa, db)
    datapoints_by_co: dict[str, list[KnxTraceDatapointOut]] = {
        co.id: [dp for ga in co.group_addresses for dp in ga.datapoints] for co in datapoint_context.comm_objects
    }
    for co_id, datapoints in datapoints_by_co.items():
        if co_id in by_id:
            by_id[co_id].datapoints = datapoints

    device = _device_out_from_row(device_row)
    links_by_device_id = await _load_device_hierarchy_links(db, [device_row["id"]])
    links_by_device_id = await _filter_device_hierarchy_links(db, principal, links_by_device_id)
    return KnxDeviceDetailOut(
        **_with_hierarchy_links(device, links_by_device_id.get(device_row["id"])).model_dump(),
        comm_objects=list(by_id.values()),
    )


@router.get("/devices/{pa}/datapoints", response_model=KnxDeviceDatapointsContextOut)
async def get_knx_device_datapoints(
    pa: str,
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> KnxDeviceDatapointsContextOut:
    if not await _knx_device_schema_ready(db):
        return KnxDeviceDatapointsContextOut(pa=pa)

    principal = _principal_from_dependency(_user)
    context = await build_device_datapoints_context(pa, db)
    if _is_admin_principal(principal):
        return context

    device_row = await db.fetchone("SELECT id FROM knx_devices WHERE individual_address = ?", (pa,))
    allowed_device_ids, allowed_ga_addresses = await _authorized_knx_device_scope(db, principal)
    if device_row is None or device_row["id"] not in allowed_device_ids:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"KNX Gerät {pa} nicht gefunden")

    context.datapoints = [datapoint for datapoint in context.datapoints if datapoint.ga_address in allowed_ga_addresses]
    for comm_object in context.comm_objects:
        comm_object.group_addresses = [ga for ga in comm_object.group_addresses if ga.address in allowed_ga_addresses]
    return context


@router.put(
    "/devices/{pa}/hierarchy-links",
    response_model=KnxDeviceDetailOut,
    dependencies=[Depends(contract_audit("PUT", "/api/v1/knxproj/devices/{pa}/hierarchy-links"))],
)
async def set_knx_device_hierarchy_links(
    pa: str,
    body: KnxDeviceHierarchyLinksIn,
    request: Request = None,
    _user: str = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> KnxDeviceDetailOut:
    if not await _knx_device_schema_ready(db):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"KNX Gerät {pa} nicht gefunden")

    device_row = await db.fetchone("SELECT id FROM knx_devices WHERE individual_address = ?", (pa,))
    if not device_row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"KNX Gerät {pa} nicht gefunden")

    node_ids = list(dict.fromkeys(str(node_id).strip() for node_id in body.node_ids if str(node_id).strip()))
    if node_ids:
        placeholders = ",".join("?" * len(node_ids))
        rows = await db.fetchall(f"SELECT id FROM hierarchy_nodes WHERE id IN ({placeholders})", node_ids)
        existing_node_ids = {row["id"] for row in rows}
        missing = [node_id for node_id in node_ids if node_id not in existing_node_ids]
        if missing:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Hierarchie-Knoten nicht gefunden: {', '.join(missing)}")

    now = datetime.now(UTC).isoformat()
    await db.execute("DELETE FROM hierarchy_device_links WHERE device_id = ?", (device_row["id"],))
    if node_ids:
        await db.executemany(
            "INSERT INTO hierarchy_device_links (id, node_id, device_id, created_at) VALUES (?, ?, ?, ?)",
            [(str(uuid_mod.uuid4()), node_id, device_row["id"], now) for node_id in node_ids],
        )
    if not getattr(db, "in_transaction", False):
        await db.commit()
    if request is not None:
        set_contract_audit_summary(request, resource_count=len(node_ids), payload=sorted(node_ids))
    # get_admin_user already verified admin status; reconstruct as admin Principal so
    # get_knx_device skips the non-admin GA-scope filter regardless of the username.
    admin_principal = Principal(subject=_user, type="user", is_admin=True) if isinstance(_user, str) else _user
    return await get_knx_device(pa=pa, _user=admin_principal, db=db)


@router.get("/group-addresses/{ga:path}/devices", response_model=KnxDevicePage)
async def list_knx_devices_for_group_address(
    ga: str,
    page: int = Query(0, ge=0),
    size: int = Query(50, ge=1, le=500),
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> KnxDevicePage:
    try:
        ga = normalize_ga(ga)
    except InvalidGroupAddress as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if not await _knx_device_schema_ready(db):
        return KnxDevicePage(items=[], total=0, page=page, size=size, pages=1)

    principal = _principal_from_dependency(_user)
    if not _is_admin_principal(principal):
        allowed_addresses = await _authorized_knx_group_addresses(db, principal, [ga])
        if ga not in allowed_addresses:
            return KnxDevicePage(items=[], total=0, page=page, size=size, pages=1)

    count_row = await db.fetchone(
        """SELECT COUNT(DISTINCT d.id) AS n
           FROM knx_devices d
           JOIN knx_comm_objects co ON co.device_id = d.id
           JOIN knx_co_ga_links l ON l.comm_object_id = co.id
           WHERE l.ga_address = ?""",
        (ga,),
    )
    total = count_row["n"] if count_row else 0

    rows = await db.fetchall(
        f"""SELECT DISTINCT
               d.individual_address AS pa,
               d.name,
               d.product_name AS manufacturer,
               d.product_refid AS order_number,
               d.hardware2program_refid AS app_ref,
               d.imported_at
           FROM knx_devices d
           JOIN knx_comm_objects co ON co.device_id = d.id
           JOIN knx_co_ga_links l ON l.comm_object_id = co.id
           WHERE l.ga_address = ?
           ORDER BY {pa_order_by_sql("d.individual_address")}
           LIMIT ? OFFSET ?""",
        (ga, size, page * size),
    )
    pages = max(1, (total + size - 1) // size)
    return KnxDevicePage(
        items=[_device_out_from_row(row) for row in rows],
        total=total,
        page=page,
        size=size,
        pages=pages,
    )


async def _merge_conflicts(db: Database) -> list[GroupAddressMergeConflict]:
    rows = await db.fetchall("SELECT address, spelling, field, kept, dropped FROM knx_ga_merge_conflicts ORDER BY address, spelling, field")
    return [GroupAddressMergeConflict(**dict(row)) for row in rows]


async def _stored_group_address_style(db: Database) -> str | None:
    """The style recorded for the project, ``None`` when none was ever recorded."""
    row = await db.fetchone("SELECT group_address_style FROM knx_project WHERE id = 1")
    return row["group_address_style"] if row else None


async def _group_address_style(db: Database) -> str:
    return await _stored_group_address_style(db) or DEFAULT_GROUP_ADDRESS_STYLE


async def _save_group_address_style(db: Database, style: str) -> None:
    """Record the project's style; the caller commits."""
    await db.execute(
        "INSERT INTO knx_project (id, group_address_style) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET group_address_style=excluded.group_address_style",
        (style,),
    )


def _address_in_project_notation(q: str, style: str) -> str | None:
    """Internal address for a search text written exactly in the project's notation, else None."""
    address = try_normalize_ga(q)
    if address is None or format_ga(address, style) != q.strip():
        return None
    return address


@router.get("/group-addresses", response_model=GroupAddressPage)
async def list_group_addresses(
    q: str = Query("", description="Suche in Adresse, Name oder Beschreibung"),
    page: int = Query(0, ge=0),
    size: int = Query(100, ge=1, le=500),
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> GroupAddressPage:
    """Importierte KNX Gruppenadressen abfragen. Unterstützt Volltextsuche.

    Adressen sind intern dreistufig gespeichert; eine Suche in der Schreibweise
    des Projektstils findet die Adresse zusätzlich exakt.
    """
    principal = _principal_from_dependency(_user)
    style = await _group_address_style(db)
    exact = _address_in_project_notation(q, style)
    if not _is_admin_principal(principal):
        if q:
            like = f"%{q}%"
            candidate_rows = await db.fetchall(
                f"""SELECT address, name, description, dpt, imported_at
                   FROM knx_group_addresses
                   WHERE address LIKE ? OR name LIKE ? OR description LIKE ? OR address = ?
                   ORDER BY {ga_order_by_sql("address")}""",
                (like, like, like, exact),
            )
        else:
            candidate_rows = await db.fetchall(
                f"""SELECT address, name, description, dpt, imported_at
                   FROM knx_group_addresses
                   ORDER BY {ga_order_by_sql("address")}""",
            )
        allowed_addresses = await _authorized_knx_group_addresses(
            db,
            principal,
            [row["address"] for row in candidate_rows],
        )
        authorized_rows = [row for row in candidate_rows if row["address"] in allowed_addresses]
        offset = page * size
        return GroupAddressPage(
            total=len(authorized_rows),
            items=[GroupAddressOut(**dict(row)) for row in authorized_rows[offset : offset + size]],
            group_address_style=style,
        )

    if q:
        like = f"%{q}%"
        rows = await db.fetchall(
            f"""SELECT address, name, description, dpt, imported_at
               FROM knx_group_addresses
               WHERE address LIKE ? OR name LIKE ? OR description LIKE ? OR address = ?
               ORDER BY {ga_order_by_sql("address")}
               LIMIT ? OFFSET ?""",
            (like, like, like, exact, size, page * size),
        )
        count_row = await db.fetchone(
            """SELECT COUNT(*) AS n FROM knx_group_addresses
               WHERE address LIKE ? OR name LIKE ? OR description LIKE ? OR address = ?""",
            (like, like, like, exact),
        )
    else:
        rows = await db.fetchall(
            f"""SELECT address, name, description, dpt, imported_at
               FROM knx_group_addresses
               ORDER BY {ga_order_by_sql("address")}
               LIMIT ? OFFSET ?""",
            (size, page * size),
        )
        count_row = await db.fetchone(
            "SELECT COUNT(*) AS n FROM knx_group_addresses",
        )

    total = count_row["n"] if count_row else 0
    return GroupAddressPage(
        total=total,
        items=[GroupAddressOut(**dict(r)) for r in rows],
        group_address_style=style,
        merge_conflicts=await _merge_conflicts(db),
    )


@router.delete(
    "/group-addresses",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(contract_audit("DELETE", "/api/v1/knxproj/group-addresses"))],
)
async def clear_group_addresses(
    request: Request = None,
    _user: str = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> None:
    """Alle importierten KNX Gruppenadressen löschen."""
    addresses = [row["address"] for row in await db.fetchall("SELECT address FROM knx_group_addresses ORDER BY address")]
    await db.execute_and_commit("DELETE FROM knx_group_addresses")
    if request is not None:
        set_contract_audit_summary(request, resource_count=len(addresses), payload=addresses)
