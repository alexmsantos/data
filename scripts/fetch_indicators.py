from hashlib import sha256
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
import os
import json
import math
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
import sys

BASE = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/"
SERIES = {
    "inflation": ("prc_hicp_minr", "Inflação (IHPC)", {"unit": "RCH_A", "coicop18": "TOTAL"}, 24),
    "unemployment": ("une_rt_m", "Taxa de desemprego", {"unit": "PC_ACT", "sex": "T", "age": "TOTAL", "s_adj": "SA", "freq": "M"}, 24),
    "gdp": ("namq_10_gdp", "PIB — variação homóloga em volume", {"unit": "CLV_PCH_SM", "na_item": "B1GQ", "s_adj": "SCA"}, 20),
    "population": ("demo_gind", "População residente", {"freq": "A", "indic_de": "JAN"}, 10),
    "birth_rate": ("demo_gind", "Taxa de natalidade", {"freq": "A", "indic_de": "GBIRTHRT"}, 10),
    "fertility": ("demo_find", "Índice de fecundidade", {"freq": "A", "indic_de": "TOTFERRT"}, 10),
    "life_expectancy": ("demo_mlexpec", "Esperança média de vida à nascença", {"freq": "A", "unit": "YR", "age": "Y_LT1", "sex": "T"}, 10),
    "house_prices": ("prc_hpi_q", "Preços das casas — variação homóloga", {"freq": "Q", "unit": "RCH_A", "purchase": "TOTAL"}, 20),
    "rents": ("prc_hicp_minr", "Rendas — variação homóloga", {"unit": "RCH_A", "coicop18": "CP041"}, 24),
    "annual_salary": ("nama_10_fte", "Salário médio anual (tempo inteiro)", {"freq": "A", "unit": "EUR"}, 10),
    "public_debt": ("gov_10q_ggdebt", "Dívida pública (% do PIB)", {"freq": "Q", "unit": "PC_GDP", "sector": "S13", "na_item": "GD"}, 20),
    "net_migration": ("demo_gind", "Saldo migratório (com ajustamento estatístico)", {"freq": "A", "indic_de": "CNMIGRAT"}, 10),
    "poverty_risk": ("ilc_li02", "Taxa de risco de pobreza", {"freq": "A", "unit": "PC", "sex": "T", "age": "TOTAL", "statinfo": "MED_EI", "rskpovth": "B_60"}, 10),
    "youth_unemployment": ("une_rt_m", "Desemprego jovem", {"unit": "PC_ACT", "sex": "T", "age": "Y_LT25", "s_adj": "SA", "freq": "M"}, 24),
    "minimum_wage": ("earn_mw_cur", "Salário mínimo nacional (equivalente a 12 meses)", {"freq": "S", "currency": "EUR"}, 20),
    "leaving_home_age": ("yth_demo_030", "Idade de saída de casa dos pais", {"freq": "A", "unit": "AVG", "sex": "T"}, 10),
    "gender_pay_gap": ("earn_gr_gpgr2", "Desigualdade salarial entre homens e mulheres", {"freq": "A", "unit": "PC", "nace_r2": "B-S_X_O"}, 10),
    "early_school_leaving": ("edat_lfse_14", "Abandono escolar precoce", {"freq": "A", "unit": "PC", "sex": "T", "age": "Y18-24", "wstatus": "POP"}, 10),
    "renewable_energy": ("nrg_ind_ren", "Energias renováveis", {"freq": "A", "unit": "PC", "nrg_bal": "REN"}, 10),
}
UNITS = {"minimum_wage": "€", "leaving_home_age": "anos", "net_migration": "pessoas", "population": "habitantes", "birth_rate": "‰", "fertility": "filhos por mulher", "life_expectancy": "anos", "annual_salary": "€"}
GROUPS = {"leaving_home_age": "housing", "gender_pay_gap": "society", "early_school_leaving": "society", "renewable_energy": "environment", "net_migration": "demography", "poverty_risk": "society", "population": "demography", "birth_rate": "demography", "fertility": "demography", "life_expectancy": "demography", "house_prices": "housing", "rents": "housing"}
CORE = {"inflation", "unemployment", "gdp"}

EU_EXCLUDED = {"population", "net_migration", "minimum_wage"}

def category_index(data, dim):
    idx = data["dimension"][dim]["category"]["index"]
    return {v: i for i, v in enumerate(idx)} if isinstance(idx, list) else idx

def extract_history(data, geo):
    ids, sizes = data["id"], data["size"]
    geos = category_index(data, "geo")
    if geo not in geos:
        return []
    values, status = data["value"], data.get("status", {})
    history = []
    for period, i in sorted(category_index(data, "time").items()):
        position = 0
        for dim, size in zip(ids, sizes):
            coord = i if dim == "time" else geos[geo] if dim == "geo" else 0
            position = position * size + coord
        value = values[position] if isinstance(values, list) and position < len(values) else values.get(str(position)) if isinstance(values, dict) else None
        if isinstance(value, (int, float)) and math.isfinite(value):
            row = {"period": period, "value": value}
            flag = status.get(str(position)) if isinstance(status, dict) else status[position] if isinstance(status, list) and position < len(status) else None
            if flag:
                row["status"] = flag
            history.append(row)
    return history

def fetch(item):
    key, (dataset, label, filters, limit) = item
    geos = ["PT"] if key in EU_EXCLUDED else ["PT", "EU27_2020"]
    url = BASE + dataset + "?" + urlencode({"lang": "EN", "geo": geos, "lastTimePeriod": limit, **filters}, doseq=True)
    with urlopen(Request(url, headers={"User-Agent": "UltimaHora/1.0"}), timeout=20) as response:
        data = json.load(response)
    ids, sizes = data["id"], data["size"]
    if any(n != 1 for d, n in zip(ids, sizes) if d not in {"time", "geo"}):
        raise ValueError(f"{key}: unexpected dimensions {dict(zip(ids, sizes))}")
    for dimension, expected in filters.items():
        if list(category_index(data, dimension)) != [expected]:
            raise ValueError(f"{key}: unexpected {dimension}")
    returned_geos = set(category_index(data, "geo"))
    if "PT" not in returned_geos or not returned_geos.issubset(geos):
        raise ValueError(f"{key}: unexpected geography {returned_geos}")
    history = extract_history(data, "PT")
    if len(history) < 2:
        raise ValueError(f"{key}: insufficient valid observations")
    result = {"label": label, "unit": UNITS.get(key, "%"), "source": "Eurostat", "dataset": dataset, "url": url, "latest": history[-1], "previous": history[-2], "history": history}
    eu = extract_history(data, "EU27_2020")
    if len(eu) >= 2:
        common = set(row["period"] for row in history) & set(row["period"] for row in eu)
        if common:
            period = max(common)
            result["comparison"] = {"geo": "EU27_2020", "label": "União Europeia (UE-27)", "latest": eu[-1], "history": eu, "common_period": period, "portugal": next(row for row in history if row["period"] == period), "eu": next(row for row in eu if row["period"] == period)}
    return key, result

def main():
    path = Path("digest/indicators.json")
    old = json.loads(path.read_text(encoding="utf-8")).get("indicators", {}) if path.exists() else {}
    indicators = dict(old)
    attempted_at = datetime.now(timezone.utc).isoformat()

    def safe_fetch(item):
        try:
            return *fetch(item), None
        except Exception as exc:
            transient = (isinstance(exc, HTTPError) and exc.code in {500, 502, 503, 504}
                         and not exc.headers.get("Retry-After")) or isinstance(exc, TimeoutError) or (
                         isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError))
            print(f"::warning::{item[0]}: {type(exc).__name__}", file=sys.stderr)
            return item[0], None, "transient_upstream" if transient else "unclassified"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(safe_fetch, SERIES.items()))
    failed = {key: error for key, _, error in results if error}
    success = {key: row for key, row, _ in results if row is not None}
    indicators.update(success)
    for key, row in indicators.items():
        row["category"] = GROUPS.get(key, "economy")
        row["frequency"] = "monthly" if key in {"inflation", "unemployment", "rents", "youth_unemployment"} else "quarterly" if key in {"gdp", "house_prices", "public_debt"} else "semiannual" if key == "minimum_wage" else "annual"
    payload = json.dumps({"country": "PT", "indicators": indicators}, ensure_ascii=False, indent=2) + "\n"
    summary = {
        "attemptedAt": attempted_at,
        "snapshotSha256": sha256(payload.encode()).hexdigest() if success else None,
        "successfulCollectionAt": datetime.now(timezone.utc).isoformat() if success else None,
        "updated": sorted(key for key in success if indicators[key] != old.get(key)),
        "unchanged": sorted(key for key in success if indicators[key] == old.get(key)),
        "preserved": sorted(failed.keys() & old.keys()),
        "failed": failed,
        "referencePeriods": {key: row["latest"]["period"] for key, row in indicators.items()},
    }
    if status_path := os.getenv("INDICATORS_STATUS"):
        Path(status_path).write_text(json.dumps(summary, ensure_ascii=False))
    if step_summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a") as output:
            output.write("### Indicators collection\n\n```json\n" + json.dumps(summary, indent=2) + "\n```\n")
    if not success:
        if set(failed.values()) == {"transient_upstream"}:
            print("ULTIMAHORA_RETRYABLE:INDICATORS_ALL_UPSTREAM_TRANSIENT")
        raise SystemExit("No indicator series were collected. Existing data preserved.")
    if not CORE.issubset(indicators):
        raise ValueError("Missing core indicators; existing file left untouched")
    print(f"Available indicators: {len(indicators)} of {len(SERIES)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)
    print("Indicator file written.")

if __name__ == "__main__":
    main()
