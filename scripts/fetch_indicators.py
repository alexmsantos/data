import json
import math
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor

BASE = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/"
SERIES = {
    "inflation": ("prc_hicp_minr", "Inflação (IHPC)", {"unit": "RCH_A", "coicop18": "TOTAL"}, 24),
    "unemployment": ("une_rt_m", "Taxa de desemprego", {"unit": "PC_ACT", "sex": "T", "age": "TOTAL", "s_adj": "SA", "freq": "M"}, 24),
    "gdp": ("namq_10_gdp", "PIB — variação homóloga em volume", {"unit": "CLV_PCH_SM", "na_item": "B1GQ", "s_adj": "SCA"}, 20),
}

def fetch(item):
    key, (dataset, label, filters, limit) = item
    url = BASE + dataset + "?" + urlencode({"lang": "EN", "geo": "PT", "lastTimePeriod": limit, **filters})
    with urlopen(Request(url, headers={"User-Agent": "UltimaHora/1.0"}), timeout=20) as response:
        data = json.load(response)
    ids, sizes = data["id"], data["size"]
    t = ids.index("time")
    if any(n != 1 for i, n in enumerate(sizes) if i != t):
        raise ValueError(f"{key}: unexpected dimensions {dict(zip(ids, sizes))}; categories: { {d: data['dimension'][d]['category']['index'] for d in ids if d != 'time'} }")
    for dimension, expected in {"geo": "PT", **filters}.items():
        categories = data["dimension"][dimension]["category"]["index"]
        if list(categories) != [expected]:
            raise ValueError(f"{key}: unexpected {dimension}: {categories}")
    idx = data["dimension"]["time"]["category"]["index"]
    if isinstance(idx, list):
        idx = {period: i for i, period in enumerate(idx)}
    values = data["value"]
    status = data.get("status", {})
    history = []
    for period, i in sorted(idx.items()):
        value = values[i] if isinstance(values, list) else values.get(str(i))
        if isinstance(value, (int, float)) and math.isfinite(value):
            row = {"period": period, "value": value}
            if isinstance(status, dict) and str(i) in status:
                row["status"] = status[str(i)]
            history.append(row)
    if len(history) < 2:
        raise ValueError(f"{key}: insufficient valid observations")
    return key, {"label": label, "unit": "%", "source": "Eurostat", "dataset": dataset, "url": url, "latest": history[-1], "previous": history[-2], "history": history}

def main():
    with ThreadPoolExecutor(max_workers=3) as pool:
        indicators = dict(pool.map(fetch, SERIES.items()))
    path = Path("digest/indicators.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"country": "PT", "indicators": indicators}, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)
    print("All three series validated structurally.")

if __name__ == "__main__":
    main()
