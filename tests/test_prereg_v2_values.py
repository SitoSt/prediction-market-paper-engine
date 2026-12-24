"""The numbers frozen in docs/research/memecoin-go-no-go-v2.md must be the ones the code uses.

The document is a preregistration: if a constant moves in the code, either this test fails or the document (with its
new version and cut) must change first. Rows marked DOC_ONLY have no constant in the code (they are criteria applied
by the report) and are only checked to be present.
"""

import inspect
import re
from decimal import Decimal
from pathlib import Path

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin import slots, strategies_v2
from prediction_engine.memecoin.edge import collect, rug, shadows, stats
from prediction_engine.memecoin.edge.types import UnseenPolicy

DOCUMENT = Path(__file__).resolve().parents[1] / "docs" / "research" / "memecoin-go-no-go-v2.md"
ROW = re.compile(r"^\| `(?P<key>[a-z0-9_]+)` \| (?P<value>[^|]+?) \|$", re.MULTILINE)
SETTINGS = MemecoinSettings()
DOC_ONLY = object()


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
        "etiqueta_rug": rug.RUG_TAG,
        "etiqueta_bootstrap": stats.BOOTSTRAP_TAG,
        "etiqueta_nula": strategies_v2.NULL_TAG,
        "rug_tasa_decide": SETTINGS.operator_rug_rate,
    }
    for name in ("plan_stop_pct", "plan_partial_at_pct", "plan_partial_fraction", "plan_trailing_pct", "plan_cap_pct",
                 "plan_max_hold_seconds", "plan_max_hold_after_partial_seconds", "reentry_cooldown_seconds",
                 "entry_size_sol", "capital_sol", "account_deposit_sol", "network_fee_sol", "dex_fee_rate",
                 "latency_seconds", "max_slippage", "entry_max_price_deviation", "max_size_liquidity_fraction",
                 "operator_rug_rate", "universe_min_liquidity_usd", "reference_max_age_seconds",
                 "coverage_max_age_seconds"):
        expected[name] = getattr(SETTINGS, name)
    expected["min_sombras_validas"] = default(stats.build_pair_diffs, "min_shadows")   # a missing function fails, never skips
    return expected


def same(document: str, code) -> bool:
    try:
        return Decimal(document) == Decimal(str(code))
    except ArithmeticError:
        return document == str(code)


def test_every_number_in_the_document_is_the_one_in_the_code():
    values = frozen_values()
    expected = code_values()
    checked = {key: (values[key], code) for key, code in expected.items() if code is not DOC_ONLY}
    assert checked and set(expected) <= set(values), sorted(set(expected) - set(values))
    wrong = {key: pair for key, pair in checked.items() if not same(*pair)}
    assert not wrong, f"document vs code: {wrong}"


def test_the_rows_without_a_code_constant_are_the_council_values():
    values = frozen_values()
    council = {"semilla": 20261012, "rug_tasa_descarte": "0.05", "rug_tasa_informativa": "0.005",
               "cobertura_diaria_minima": "0.90", "min_entradas": 500, "min_semanas": 4, "min_dias_con_entradas": 25,
               "min_tokens": 30, "max_cuota_token": "0.10", "max_cuota_dia_o_token_ventaja": "0.25",
               "mejor_fraccion_descartada": "0.05", "desvio_exclusion_max": "0.10", "censura_horas": 48,
               "bloqueo_horas": 24}
    assert {key: same(values[key], value) for key, value in council.items()} == dict.fromkeys(council, True)


def test_the_table_has_no_unknown_or_duplicated_rows():
    text = DOCUMENT.read_text(encoding="utf-8")
    keys = [m["key"] for m in ROW.finditer(text)]
    known = set(code_values()) | {"semilla", "rug_tasa_descarte", "rug_tasa_informativa", "cobertura_diaria_minima",
                                  "min_entradas", "min_semanas", "min_dias_con_entradas", "min_tokens",
                                  "max_cuota_token", "max_cuota_dia_o_token_ventaja", "mejor_fraccion_descartada",
                                  "desvio_exclusion_max", "censura_horas", "bloqueo_horas"}
    assert len(keys) == len(set(keys)) and set(keys) == known             # a new row must be checked here


def test_the_seed_is_written_once_and_everywhere_the_same():
    text = DOCUMENT.read_text(encoding="utf-8")
    assert set(re.findall(r"\b2026\d{4}\b", text)) == {"20261012"}
    assert frozen_values()["semilla"] == "20261012"


def test_the_document_states_what_it_must_before_the_cut():
    text = DOCUMENT.read_text(encoding="utf-8")
    for needle in ("commit fechado", "v3", "No concluyente", "Bonferroni", "una sola vez", "no se toc"):
        assert needle.lower() in text.lower(), needle


def test_the_pair_rules_in_the_code_are_the_documented_values():
    from prediction_engine.memecoin.edge import coverage

    values = frozen_values()
    in_code = {
        "min_sombras_validas": stats.MIN_VALID_SHADOWS,
        "desvio_exclusion_max": stats.BIAS_LIMIT,
        "censura_horas": stats.CENSOR_WINDOW.total_seconds() / 3600,
        "bloqueo_horas": stats.LOCK_AFTER_EXIT.total_seconds() / 3600,
        "cobertura_diaria_minima": Decimal(coverage.MIN_COVERAGE_PERCENT) / 100,
    }
    assert {key: same(values[key], code) for key, code in in_code.items()} == dict.fromkeys(in_code, True)


def test_the_discard_rules_in_the_code_are_the_documented_values():
    from prediction_engine.memecoin.edge import discard

    values = frozen_values()
    in_code = {
        "rug_tasa_decide": discard.DECISIVE_RATE,
        "rug_tasa_descarte": discard.STRESS_RATE,
        "rug_tasa_informativa": discard.INFORMATIVE_RATE,
        "min_entradas": discard.MIN_ENTRIES,
        "min_semanas": discard.MIN_SPAN_DAYS // 7,
        "min_dias_con_entradas": discard.MIN_DAYS_WITH_ENTRIES,
        "min_tokens": discard.MIN_TOKENS,
        "max_cuota_token": discard.MAX_TOKEN_SHARE,
        "max_cuota_dia_o_token_ventaja": discard.CONCENTRATION_LIMIT,
        "mejor_fraccion_descartada": discard.BEST_FRACTION,
    }
    assert {key: same(values[key], code) for key, code in in_code.items()} == dict.fromkeys(in_code, True)
    assert discard.COST_MULTIPLIER == Decimal("1.5")                       # the document states "x1,5" in words
