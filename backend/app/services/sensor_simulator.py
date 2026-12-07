import random
from app.core.constants import PRODUCE_HANDLING_PROFILES

SEVERITY_RANK = {"NORMAL": 0, "WARNING": 1, "CRITICAL": 2}


def _infer_prev_metric_status(previous: dict | None, metric: str) -> str | None:
    if not previous or not isinstance(previous, dict):
        return None
    status_key = "temperature_status" if metric == "temperature" else "humidity_status"
    if previous.get(status_key) in SEVERITY_RANK:
        return previous[status_key]
    val = previous.get(metric)
    low_key = "configured_temp_min" if metric == "temperature" else "configured_humidity_min"
    high_key = "configured_temp_max" if metric == "temperature" else "configured_humidity_max"
    low = previous.get(low_key)
    high = previous.get(high_key)
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (val, low, high)):
        return None
    if val < low or val > high:
        excess = max(low - val, val - high)
        crit = 2.0 if metric == "temperature" else 10.0
        return "CRITICAL" if excess >= crit else "WARNING"
    prev_overall = previous.get("status")
    if prev_overall in ("WARNING", "CRITICAL"):
        margin = 0.2 if metric == "temperature" else 1.0
        if val < low + margin or val > high - margin:
            return "WARNING"
    return "NORMAL"


def _classify_metric(
    value: float,
    low: float,
    high: float,
    *,
    critical_delta: float,
    hysteresis_margin: float,
    prev_value: float | None,
    prev_low: float | None,
    prev_high: float | None,
    prev_status: str | None,
) -> str:
    excess = max(low - value, value - high, 0.0)
    prev_out = bool(
        prev_value is not None
        and prev_low is not None
        and prev_high is not None
        and (prev_value < prev_low or prev_value > prev_high)
    )
    if excess > 0:
        if excess >= critical_delta or prev_out:
            return "CRITICAL"
        return "WARNING"
    if prev_status in ("WARNING", "CRITICAL"):
        if value < low + hysteresis_margin or value > high - hysteresis_margin:
            return "WARNING"
    return "NORMAL"


def classify_reading_detailed(reading: dict, previous: dict | None) -> dict[str, str]:
    """Classify temperature and humidity independently, then take max overall severity."""
    temp = reading["temperature"]
    humidity = reading["humidity"]
    t_low, t_high = reading["configured_temp_min"], reading["configured_temp_max"]
    h_low, h_high = reading["configured_humidity_min"], reading["configured_humidity_max"]

    prev_valid_temp = (
        previous
        and isinstance(previous.get("temperature"), (int, float))
        and isinstance(previous.get("configured_temp_min"), (int, float))
        and isinstance(previous.get("configured_temp_max"), (int, float))
    )
    prev_valid_hum = (
        previous
        and isinstance(previous.get("humidity"), (int, float))
        and isinstance(previous.get("configured_humidity_min"), (int, float))
        and isinstance(previous.get("configured_humidity_max"), (int, float))
    )

    temp_status = _classify_metric(
        temp,
        t_low,
        t_high,
        critical_delta=2.0,
        hysteresis_margin=0.2,
        prev_value=previous["temperature"] if prev_valid_temp else None,
        prev_low=previous["configured_temp_min"] if prev_valid_temp else None,
        prev_high=previous["configured_temp_max"] if prev_valid_temp else None,
        prev_status=_infer_prev_metric_status(previous, "temperature"),
    )
    humidity_status = _classify_metric(
        humidity,
        h_low,
        h_high,
        critical_delta=10.0,
        hysteresis_margin=1.0,
        prev_value=previous["humidity"] if prev_valid_hum else None,
        prev_low=previous["configured_humidity_min"] if prev_valid_hum else None,
        prev_high=previous["configured_humidity_max"] if prev_valid_hum else None,
        prev_status=_infer_prev_metric_status(previous, "humidity"),
    )
    overall = temp_status if SEVERITY_RANK[temp_status] >= SEVERITY_RANK[humidity_status] else humidity_status
    return {
        "temperature_status": temp_status,
        "humidity_status": humidity_status,
        "status": overall,
    }


def classify_reading(reading: dict, previous: dict | None) -> str:
    """Classify excursion severity with independent per-metric hysteresis."""
    return classify_reading_detailed(reading, previous)["status"]


def generate_stateless_reading(
    shipment_id: str,
    produce_type: str,
    scenario: str,
    step: int,
    temperature_range: tuple[float, float] | None = None,
    *,
    sim_algo_version: int = 2,
) -> dict:
    """Generate reproducible simulated values for a persisted sequence position."""
    if scenario not in (
        "NORMAL",
        "TEMP_EXCURSION",
        "HUMIDITY_EXCURSION",
        "DOOR_OPEN_EVENT",
        "REFRIGERATION_FAILURE",
        "RECOVERY_AFTER_EXCURSION",
        "TRANSIT_DELAY",
    ) or step < 0:
        raise ValueError("Unsupported scenario or reading index")

    profile = PRODUCE_HANDLING_PROFILES.get(produce_type, PRODUCE_HANDLING_PROFILES["TOMATO"])
    rng = random.Random(f"{shipment_id}:{scenario}:{step}")
    low, high = temperature_range or (profile["min_temp_c"], profile["max_temp_c"])
    low = float(low)
    high = float(high)
    humidity_low, humidity_high = float(profile["min_humidity_pct"]), float(profile["max_humidity_pct"])

    temperature = (low + high) / 2.0 + rng.gauss(0, 0.3)
    temp_excursion_active = False
    if scenario == "TEMP_EXCURSION" and 3 <= step < 7:
        temperature = high + 1.0 + (step - 3) * 0.8
        temp_excursion_active = True

    humidity = (humidity_low + humidity_high) / 2.0 + rng.gauss(0, 1.0)
    humidity_excursion_active = False
    downward_humidity_excursion = humidity_high >= 99.0 and sim_algo_version >= 2

    if scenario == "HUMIDITY_EXCURSION" and 3 <= step < 7:
        humidity_excursion_active = True
        if downward_humidity_excursion:
            humidity = humidity_low - 2.0 - (step - 3) * 1.5
        else:
            humidity = humidity_high + 2.0 + (step - 3) * 1.5

    if scenario == "DOOR_OPEN_EVENT" and 2 <= step < 5:
        temp_excursion_active = True
        humidity_excursion_active = True
        temperature = high + 0.7 + (step - 2) * 0.5
        if downward_humidity_excursion:
            humidity = humidity_low - 2.5 - (step - 2) * 1.0
        else:
            humidity = humidity_high + 2.0

    if scenario == "REFRIGERATION_FAILURE" and 3 <= step < 10:
        temp_excursion_active = True
        temperature = high + 0.5 + (step - 3) * 0.8

    if scenario == "RECOVERY_AFTER_EXCURSION" and step < 5:
        offset = max(0.0, 3.0 - step * 0.75)
        temperature = high + offset
        if offset > 0:
            temp_excursion_active = True

    if sim_algo_version >= 2:
        temperature = round(temperature, 1)
        humidity = round(min(100.0, max(0.0, humidity)), 1)
        if not temp_excursion_active:
            temperature = round(min(high, max(low, temperature)), 1)
        elif low <= temperature <= high:
            temperature = round(high + 0.1, 1)
        if not humidity_excursion_active:
            humidity = round(min(humidity_high, max(humidity_low, humidity)), 1)
        elif humidity_low <= humidity <= humidity_high:
            humidity = round(max(0.0, humidity_low - 0.5), 1) if downward_humidity_excursion else round(min(100.0, humidity_high + 0.5), 1)
    else:
        if scenario in ("NORMAL", "TRANSIT_DELAY"):
            temperature = min(high, max(low, temperature))
            humidity = min(humidity_high, max(humidity_low, humidity))
        temperature, humidity = round(temperature, 1), round(min(100, max(0, humidity)), 1)

    t_status = "CRITICAL" if (temperature < low or temperature > high) else "NORMAL"
    h_status = "CRITICAL" if (humidity < humidity_low or humidity > humidity_high) else "NORMAL"
    overall = t_status if SEVERITY_RANK[t_status] >= SEVERITY_RANK[h_status] else h_status
    reading = {
        "temperature": temperature,
        "humidity": humidity,
        "configured_temp_min": low,
        "configured_temp_max": high,
        "configured_humidity_min": humidity_low,
        "configured_humidity_max": humidity_high,
        "temperature_status": t_status,
        "humidity_status": h_status,
        "status": overall,
    }
    if scenario == "TRANSIT_DELAY":
        reading["simulated_delay"] = True
    return reading
