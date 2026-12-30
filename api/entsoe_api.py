import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv

# Uvijek se čita .env iz glavne mape projekta.
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=True)

API_KEY = os.getenv("ENTSOE_API_KEY")

API_URL = "https://web-api.tp.entsoe.eu/api"

# Objavljene cijene za neki dan više se ne mijenjaju, pa se svaki
# uspješno dohvaćen dan sprema lokalno i kasnije čita bez interneta.
CACHE_DIR = Path(__file__).resolve().parents[1] / "data" / "cache"

# ENTSO-E zna odgovarati sporo (20-ak sekundi) ili kratko ne raditi,
# zato se privremene greške ponavljaju.
MAX_ATTEMPTS = 3
TIMEOUT_S = 45
RETRY_STATUS = {429, 500, 502, 503, 504, 599}


def _cache_path(day):
    return CACHE_DIR / f"entsoe_{day:%Y-%m-%d}.json"


def _read_cache(day):
    """Vraća (prices, resolution_min) za spremljeni dan ili None."""

    try:

        data = json.loads(_cache_path(day).read_text(encoding="utf-8"))

        prices = [float(p) for p in data["prices"]]
        resolution_min = int(data["resolution_minutes"])

    except (OSError, ValueError, KeyError, TypeError):

        return None

    if resolution_min <= 0 or len(prices) != 24 * 60 // resolution_min:
        return None

    return prices, resolution_min


def _write_cache(day, prices, resolution_min):

    try:

        CACHE_DIR.mkdir(parents=True, exist_ok=True)

        _cache_path(day).write_text(
            json.dumps(
                {"prices": prices, "resolution_minutes": resolution_min}
            ),
            encoding="utf-8"
        )

    except OSError as e:

        print("Cijene nisu spremljene lokalno:", type(e).__name__)


def _request_prices(session, params):
    """Šalje upit uz ponavljanje. Vraća XML tekst ili None.

    Iznimke se ne ispisuju u cijelosti jer sadrže URL s API ključem."""

    for attempt in range(1, MAX_ATTEMPTS + 1):

        try:

            response = session.get(
                API_URL,
                params=params,
                timeout=TIMEOUT_S
            )

            if response.status_code == 200:
                return response.text

            print(
                f"ENTSO-E: HTTP {response.status_code} "
                f"(pokušaj {attempt}/{MAX_ATTEMPTS})"
            )

            if response.status_code == 401:
                print("ENTSO-E ne prihvaća API ključ. Provjerite .env.")

            if response.status_code not in RETRY_STATUS:
                return None

        except requests.RequestException as e:

            print(
                f"ENTSO-E: {type(e).__name__} "
                f"(pokušaj {attempt}/{MAX_ATTEMPTS})"
            )

        if attempt < MAX_ATTEMPTS:
            time.sleep(2 * attempt)

    return None


def _period_date(period, ns):
    """Datum isporuke. Dan u Hrvatskoj počinje u 22:00 ili 23:00 UTC
    prethodnog dana, pa pomak od 2 sata daje ispravan datum."""

    start = period.find("ns:timeInterval/ns:start", ns)

    if start is None or not start.text:
        return None

    try:
        utc = datetime.strptime(start.text.strip(), "%Y-%m-%dT%H:%MZ")
    except ValueError:
        return None

    return (utc + timedelta(hours=2)).date()


def _parse_prices_from_xml(xml_text, target_date=None):
    """
    Parsira ENTSO-E Publication_MarketDocument.

    Vraća cijene iz prvog TimeSeries/Period-a koji uspije dati
    kompletan niz. Ovo je važno jer ENTSO-E često vraća više
    TimeSeries u istom odgovoru (npr. tražiš današnji dan a dobiješ
    i sutrašnji ili prošli dan) - naivno spajanje svih Point-ova
    dovelo bi do miješanja podataka iz različitih dana.

    Podržava sparse enkoding (curveType=A03) gdje pozicije s istom
    cijenom kao prethodna nisu ponovno navedene - vrijednosti se
    forward-fill-aju do sljedeće eksplicitne pozicije.

    Detektira rezoluciju iz <ns:resolution>:
      - PT15M → 96 vrijednosti
      - PT30M → 48 vrijednosti
      - PT60M → 24 vrijednosti

    Ako je zadan target_date, preskaču se razdoblja drugih dana.

    Vraća: (prices, resolution_minutes)
    """

    root = ET.fromstring(xml_text)

    ns = {
        "ns": "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"
    }

    for ts in root.findall(".//ns:TimeSeries", ns):

        for period in ts.findall(".//ns:Period", ns):

            if (
                target_date is not None
                and _period_date(period, ns) not in (None, target_date)
            ):
                continue

            res_el = period.find("ns:resolution", ns)

            if res_el is None or not res_el.text:
                continue

            text = res_el.text.upper()

            if "PT15M" in text:
                resolution_min = 15
            elif "PT30M" in text:
                resolution_min = 30
            elif "PT60M" in text or "PT1H" in text:
                resolution_min = 60
            else:
                continue

            n_expected = 24 * 60 // resolution_min

            explicit = {}

            for point in period.findall("ns:Point", ns):

                pos_el = point.find("ns:position", ns)
                price_el = point.find("ns:price.amount", ns)

                if pos_el is None or price_el is None:
                    continue

                try:
                    explicit[int(pos_el.text)] = float(price_el.text)
                except ValueError:
                    continue

            if not explicit:
                continue

            # Forward-fill za sparse enkoding (curveType=A03)
            prices = []
            last = None

            for p in range(1, n_expected + 1):

                if p in explicit:
                    last = explicit[p]

                prices.append(last)

            # Ako ni prva pozicija nije eksplicitna, ne možemo
            # forward-fill - preskoči ovaj period
            if prices[0] is None:
                continue

            return prices, resolution_min

    return [], 60


def get_prices(target_date=None):
    """Dohvaća day-ahead cijene iz ENTSO-E za područje Hrvatske.

    Ako je zadan target_date (datetime.date), dohvaća cijene samo
    za taj datum (za povijesne analize). U protivnom, pokušava
    prvo sutrašnji, a onda današnji datum (originalno ponašanje).

    Vraća dict s ključevima:
    - "prices": list[float] u prirodnoj rezoluciji (24 satne ili
      96 15-minutnih vrijednosti), ili prazna lista ako dohvat ne uspije
    - "day": "tomorrow" | "today" | "historical" | None
    - "resolution_minutes": 15 | 60 (ili None ako prazno)
    """

    session = requests.Session()

    if not API_KEY:
        print("ENTSOE_API_KEY nije postavljen u datoteci .env.")

    if target_date is not None:

        # Povijesni datum - pokušaj samo taj jedan datum
        day = datetime.combine(
            target_date,
            datetime.min.time()
        )

        attempts = [(day, "historical")]

    else:

        # Default: prvo sutra, ako ne, danas
        today = datetime.now().replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0
        )

        attempts = [
            (today + timedelta(days=1), "tomorrow"),
            (today, "today"),
        ]

    for day, label in attempts:

        cached = _read_cache(day)

        if cached is not None:

            return {

                "prices": cached[0],

                "day": label,

                "resolution_minutes": cached[1]

            }

        if not API_KEY:
            continue

        start = day.replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0
        )

        end = start + timedelta(days=1)

        params = {

            "securityToken": API_KEY,

            "documentType": "A44",

            "processType": "A01",

            "in_Domain": "10YHR-HEP------M",

            "out_Domain": "10YHR-HEP------M",

            "periodStart": start.strftime("%Y%m%d%H%M"),

            "periodEnd": end.strftime("%Y%m%d%H%M")

        }

        xml_text = _request_prices(session, params)

        if xml_text is None:
            continue

        try:

            prices, resolution_min = _parse_prices_from_xml(
                xml_text,
                day.date()
            )

        except ET.ParseError:

            print("ENTSO-E je vratio neispravan odgovor.")

            continue

        if prices:

            _write_cache(day, prices, resolution_min)

            return {

                "prices": prices,

                "day": label,

                "resolution_minutes": resolution_min

            }

    return {

        "prices": [],

        "day": None,

        "resolution_minutes": None

    }


if __name__ == "__main__":

    data = get_prices()

    print()

    print("Dan:", data["day"])
    print("Rezolucija:", data["resolution_minutes"], "min")
    print("Broj cijena:", len(data["prices"]))
    print(data["prices"])
