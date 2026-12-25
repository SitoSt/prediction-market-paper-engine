"""The numbers frozen in docs/research/memecoin-go-no-go-v2.md must be the ones the code uses.

The document is a preregistration: if a constant moves in the code, either this test fails or the document (with its
new version and cut) must change first. Every row has its constant in the code.
"""

import inspect
import re
from decimal import Decimal
from pathlib import Path

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin import slots, strategies_v2
from prediction_engine.memecoin.edge import collect, coverage, discard, shadows, stats
from prediction_engine.memecoin.edge.run import (
    FROZEN_OVERRIDES,
    FROZEN_SETTINGS,
    PREREGISTERED_SEED,
    EvalOptions,
)
from prediction_engine.memecoin.edge.types import UnseenPolicy

DOCUMENT = Path(__file__).resolve().parents[1] / "docs" / "research" / "memecoin-go-no-go-v2.md"
ROW = re.compile(r"^\| `(?P<key>[a-z0-9_]+)` \| (?P<value>[^|]+?) \|$", re.MULTILINE)
SETTINGS = MemecoinSettings()


def default(function, name):
    return inspect.signature(function).parameters[name].default


def frozen_values() -> dict[str, str]:
    values = {m["key"]: m["value"] for m in ROW.finditer(DOCUMENT.read_text(encoding="utf-8"))}
    assert values, "no value table found in the preregistration"
    return values


def code_values() -> dict:
    policy = UnseenPolicy()
    expected = {
        "k_sombras": default(collect.collect, "k"),
        "min_candidatas": default(collect.collect, "min_candidates"),
        "slot_segundos": slots.SLOT_SECONDS,
        "ventana_slots": slots.WINDOW_SLOTS,
        "min_observados": slots.MIN_OBSERVED_SLOTS,
        "max_hueco_slots": slots.MAX_GAP_SLOTS,
        "ancla_slots": slots.ANCHOR_SLOTS,
        "ruptura_factor": strategies_v2.BREAKOUT_FACTOR,
        "reversion_factor": strategies_v2.REVERSION_PRICE_FACTOR,
        "reversion_slots": slots.LAG_SLOTS,
        "reversion_liquidez_minima": strategies_v2.REVERSION_LIQUIDITY_FLOOR,
        "nula_probabilidad_inversa": strategies_v2.NULL_ODDS,
        "no_vistas_slots": policy.gap_slots,
        "recargo_no_vistas": policy.surcharge,
        "sana_fraccion_entrada": policy.healthy_min_entry_fraction,
        "sana_liquidez_minima_usd": policy.healthy_min_liquidity_usd,
        "sana_impacto_venta_max": policy.healthy_max_sell_impact,
        "bootstrap_remuestreos": default(stats.bootstrap_ratio_ci, "resamples"),
        "percentil_bajo": default(stats.bootstrap_ratio_ci, "low_pct"),
        "percentil_alto": default(stats.bootstrap_ratio_ci, "high_pct"),
        "mde_factor": default(stats.mde_from_shadows, "power_factor"),
        "mde_limite": stats.INCONCLUSIVE_MDE,
        "etiqueta_sombra": shadows.SHADOW_TAG,
        "etiqueta_bootstrap": stats.BOOTSTRAP_TAG,
        "etiqueta_nula": strategies_v2.NULL_TAG,
        "rug_tasa_decide": SETTINGS.operator_rug_rate,
    }
    expected.update({name: getattr(SETTINGS, name) for name in FROZEN_SETTINGS} | FROZEN_OVERRIDES)
    expected.update({
        "semilla": PREREGISTERED_SEED,
        "cobertura_diaria_minima": Decimal(coverage.MIN_COVERAGE_PERCENT) / 100,
        "min_entradas": discard.MIN_ENTRIES,
        "min_semanas": discard.MIN_WEEKS,
        "max_semanas": discard.MAX_WEEKS,
        "min_dias_con_entradas": discard.MIN_DAYS_WITH_ENTRIES,
        "min_tokens": discard.MIN_TOKENS,
        "max_cuota_token": discard.MAX_TOKEN_SHARE,
        "desvio_exclusion_max": stats.BIAS_LIMIT,
        "censura_horas": int(stats.CENSOR_WINDOW.total_seconds()) // 3600,
        "bloqueo_horas": int(stats.LOCK_AFTER_EXIT.total_seconds()) // 3600,
        "nivel_t_una_cola": 1 - discard.T_LEVEL,
        "coste_multiplicador_decide": discard.COST_MULTIPLIER,
        "no_vistas_max_fraccion": discard.MAX_UNSEEN_SHARE,
        "equilibrio_rug_fragil": discard.FRAGILE_RATE,
    })
    expected["min_sombras_validas"] = default(stats.build_pair_diffs, "min_shadows")   # a missing function fails, never skips
    return expected


def same(document: str, code) -> bool:
    try:
        return Decimal(document) == Decimal(str(code))
    except ArithmeticError:
        return document == str(code)


def test_the_table_and_the_code_have_the_same_rows_and_the_same_values():
    keys = [m["key"] for m in ROW.finditer(DOCUMENT.read_text(encoding="utf-8"))]
    values, expected = frozen_values(), code_values()
    assert len(keys) == len(set(keys)) and set(keys) == set(expected)              # a new row must be checked here
    wrong = {key: (values[key], code) for key, code in expected.items() if not same(values[key], code)}
    assert not wrong, f"document vs code: {wrong}"


def test_the_constants_the_evaluation_really_uses_are_the_frozen_ones():
    fields = EvalOptions.__dataclass_fields__
    assert (fields["k"].default, fields["min_candidates"].default, fields["bootstrap"].default) == (20, 10, 10000)
    assert stats.MIN_VALID_SHADOWS == default(stats.build_pair_diffs, "min_shadows")
    assert SETTINGS.operator_rug_rate == float(discard.DECISIVE_RATE)


def test_the_seed_is_written_once_and_everywhere_the_same():
    text = DOCUMENT.read_text(encoding="utf-8")
    assert set(re.findall(r"\b2026\d{4}\b", text)) == {"20261012"}
    assert frozen_values()["semilla"] == "20261012"


def test_the_document_states_what_it_must_before_the_cut():
    text = DOCUMENT.read_text(encoding="utf-8")
    for needle in ("commit fechado", "v3", "No concluyente", "Bonferroni", "una sola vez", "no se toc"):
        assert needle.lower() in text.lower(), needle
