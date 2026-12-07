from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import math
import re
from typing import Annotated, Any, Optional
from zoneinfo import ZoneInfo

from pydantic import BeforeValidator

from app.core.exceptions import ValidationError

IST_TZ = ZoneInfo("Asia/Kolkata")

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
IFSC_REGEX = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
PHONE_REGEX = re.compile(r"^\+?[1-9]\d{6,14}$")
PINCODE_REGEX = re.compile(r"^\d{6}$")

MAX_BATCH_WEIGHT_KG = 1_000_000.0
MAX_TRADE_WEIGHT_KG = 1_000_000.0
MAX_VEHICLE_PAYLOAD_KG = 200_000.0
MAX_WAREHOUSE_CAPACITY_KG = 100_000_000.0
MIN_TEMP_C = -60.0
MAX_TEMP_C = 60.0
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_UTF8_BYTES = 72


def ist_today() -> date:
    """Return the current calendar date in the business timezone (Asia/Kolkata)."""
    return datetime.now(IST_TZ).date()


def parse_calendar_date(value: Any) -> Optional[date]:
    """Parse stored date/datetime/ISO string without shifting UTC midnight calendar dates."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0 and value.microsecond == 0:
            return value.date()
        return value.astimezone(IST_TZ).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value.strip()[:10])
    raise TypeError("Unsupported date representation")


def strip_string(v: Optional[str], field_name: str = "field", min_length: int = 1, max_length: int = 500) -> Optional[str]:
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValidationError(f"{field_name} must be text")
    val = v.strip()
    if len(val) < min_length:
        raise ValidationError(f"{field_name} must contain at least {min_length} non-whitespace characters")
    if len(val) > max_length:
        raise ValidationError(f"{field_name} exceeds maximum length of {max_length}")
    return val


def clean_schema_str(v: Any, field_name: str = "field", min_length: int = 1, max_length: int = 500) -> str:
    """Pydantic-compatible non-blank trimmed string validator."""
    if isinstance(v, bool) or not isinstance(v, str):
        raise ValueError(f"{field_name} must be a valid string")
    cleaned = v.strip()
    if len(cleaned) < min_length:
        raise ValueError(f"{field_name} must contain at least {min_length} non-whitespace character(s)")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters")
    return cleaned


def clean_optional_schema_str(v: Any, field_name: str = "field", max_length: int = 500) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, str):
        raise ValueError(f"{field_name} must be a valid string")
    cleaned = v.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters")
    return cleaned


def parse_whole_gram_kg(
    value: Any,
    *,
    allow_zero: bool = False,
    max_kg: float = MAX_TRADE_WEIGHT_KG,
    field_name: str = "quantity_kg",
) -> float:
    """Validate Decimal precision before float conversion; reject bool, non-finite, sub-gram, and out-of-range inputs."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be a finite decimal number")
    if isinstance(value, (list, dict, tuple, set)):
        raise ValueError(f"{field_name} must be a finite decimal number")
    raw = value.strip() if isinstance(value, str) else str(value)
    if not raw:
        raise ValueError(f"{field_name} is required")
    try:
        dec = Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid number") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if allow_zero:
        if dec < Decimal("0"):
            raise ValueError(f"{field_name} cannot be negative")
    elif dec <= Decimal("0"):
        raise ValueError(f"{field_name} must be greater than zero")
    if dec > Decimal(str(max_kg)):
        raise ValueError(f"{field_name} cannot exceed {max_kg:g} kg")
    grams = dec * Decimal("1000")
    if grams != grams.to_integral_value():
        raise ValueError(f"{field_name} must be representable in whole grams (0.001 kg increments)")
    return float(grams / Decimal("1000"))


def parse_strict_int(
    value: Any,
    *,
    min_value: int = 1,
    max_value: int = 1_000_000_000,
    field_name: str = "value",
) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be an integer")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(f"{field_name} must be a whole integer")
        parsed = int(value)
    elif isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        parsed = int(value.strip())
    else:
        raise ValueError(f"{field_name} must be an integer")
    if parsed < min_value or parsed > max_value:
        raise ValueError(f"{field_name} must be between {min_value} and {max_value}")
    return parsed


def parse_temperature_c(
    value: Any,
    *,
    field_name: str = "temperature",
    enforce_tenth_precision: bool = False,
) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a number")
    raw = value.strip() if isinstance(value, str) else str(value)
    try:
        dec = Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite number") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if dec < Decimal(str(MIN_TEMP_C)) or dec > Decimal(str(MAX_TEMP_C)):
        raise ValueError(f"{field_name} must be between {MIN_TEMP_C:g}°C and {MAX_TEMP_C:g}°C")
    if enforce_tenth_precision:
        scaled = dec * Decimal("10")
        if scaled != scaled.to_integral_value():
            raise ValueError(f"{field_name} must use 0.1°C precision")
    return float(dec)


def is_tenth_precision_interval_feasible(temp_min: float, temp_max: float) -> bool:
    """Return True if [temp_min, temp_max] contains at least one 0.1°C grid setpoint."""
    low = Decimal(str(temp_min)) * Decimal("10")
    high = Decimal(str(temp_max)) * Decimal("10")
    low_int = int(low) if low == low.to_integral_value() or low >= 0 else int(low) - 1
    if Decimal(low_int) < low:
        low_int += 1
    high_int = int(high) if high == high.to_integral_value() or high >= 0 else int(high) - 1
    if Decimal(high_int) > high:
        high_int -= 1
    return low_int <= high_int


def _weight_type(allow_zero: bool, max_kg: float, field_name: str):
    return Annotated[
        float,
        BeforeValidator(lambda v: parse_whole_gram_kg(v, allow_zero=allow_zero, max_kg=max_kg, field_name=field_name)),
    ]


PositiveBatchWeight = _weight_type(False, MAX_BATCH_WEIGHT_KG, "initial_quantity_kg")
PositiveTradeWeight = _weight_type(False, MAX_TRADE_WEIGHT_KG, "quantity_kg")
NonNegativeTradeWeight = _weight_type(True, MAX_TRADE_WEIGHT_KG, "quantity_kg")
VehiclePayloadWeight = _weight_type(False, MAX_VEHICLE_PAYLOAD_KG, "max_payload_kg")
WarehouseCapacityWeight = _weight_type(False, MAX_WAREHOUSE_CAPACITY_KG, "capacity_kg")
WarehouseColdCapacityWeight = _weight_type(True, MAX_WAREHOUSE_CAPACITY_KG, "cold_storage_capacity_kg")


def escape_search(query: Optional[str], max_length: int = 100) -> Optional[str]:
    if not query or not isinstance(query, str):
        return None
    trimmed = query.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_length:
        trimmed = trimmed[:max_length]
    return re.escape(trimmed)


def normalize_email(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValidationError("Invalid email format")
    val = v.strip().lower()
    if not val or "@" not in val or "." not in val.split("@")[-1] or " " in val:
        raise ValidationError("Invalid email format")
    return val


def normalize_phone(v: Optional[str], *, required: bool = False, schema_mode: bool = False) -> Optional[str]:
    def _fail(msg: str):
        if schema_mode:
            raise ValueError(msg)
        raise ValidationError(msg)

    if v is None:
        if required:
            _fail("Phone number is required")
        return None
    if isinstance(v, bool) or not isinstance(v, str):
        _fail("Phone number must be text")
    collapsed = re.sub(r"[\s\-()]+", "", v.strip())
    if not collapsed:
        if required:
            _fail("Phone number is required")
        return None
    if not PHONE_REGEX.match(collapsed):
        _fail("Phone number must contain 7 to 15 digits (optional leading +)")
    return collapsed


def normalize_pincode(v: Optional[str], *, schema_mode: bool = False) -> str:
    def _fail(msg: str):
        if schema_mode:
            raise ValueError(msg)
        raise ValidationError(msg)

    if not isinstance(v, str):
        _fail("Pincode must be a 6-digit string")
    cleaned = v.strip()
    if not PINCODE_REGEX.match(cleaned):
        _fail("Pincode must be exactly 6 digits")
    return cleaned


def validate_password_policy(password: str, *, enforce_min_length: bool = True, schema_mode: bool = False) -> str:
    def _fail(msg: str):
        if schema_mode:
            raise ValueError(msg)
        raise ValidationError(msg)

    if isinstance(password, bool) or not isinstance(password, str):
        _fail("Password must be text")
    if not password or not password.strip():
        _fail("Password cannot be blank")
    if enforce_min_length and len(password) < PASSWORD_MIN_LENGTH:
        _fail(f"Password must be at least {PASSWORD_MIN_LENGTH} characters long")
    if len(password.encode("utf-8")) > PASSWORD_MAX_UTF8_BYTES:
        _fail(f"Password must not exceed {PASSWORD_MAX_UTF8_BYTES} UTF-8 bytes")
    return password


def normalize_identifier(v: Optional[str]) -> Optional[str]:
    if not v:
        return None
    return v.strip().upper()


def validate_shelf_life(days: int) -> int:
    if isinstance(days, bool) or days is None or days <= 0:
        raise ValidationError("Shelf life must be a positive integer")
    if days > 3650:
        raise ValidationError("Shelf life cannot exceed 3650 days (10 years)")
    return days


def validate_temperature_range(
    temp_min: Optional[float],
    temp_max: Optional[float],
    required: bool = False,
    *,
    enforce_tenth_precision: bool = False,
) -> None:
    if temp_min is not None:
        if isinstance(temp_min, bool) or not isinstance(temp_min, (int, float)) or not math.isfinite(temp_min):
            raise ValidationError("Minimum temperature must be a finite number")
        if temp_min < MIN_TEMP_C or temp_min > MAX_TEMP_C:
            raise ValidationError(f"Minimum temperature must be between {MIN_TEMP_C:g}°C and {MAX_TEMP_C:g}°C")
    if temp_max is not None:
        if isinstance(temp_max, bool) or not isinstance(temp_max, (int, float)) or not math.isfinite(temp_max):
            raise ValidationError("Maximum temperature must be a finite number")
        if temp_max < MIN_TEMP_C or temp_max > MAX_TEMP_C:
            raise ValidationError(f"Maximum temperature must be between {MIN_TEMP_C:g}°C and {MAX_TEMP_C:g}°C")
    if required and (temp_min is None or temp_max is None):
        raise ValidationError("Refrigeration requires both minimum and maximum temperatures")
    if (temp_min is None) != (temp_max is None):
        raise ValidationError("Both minimum and maximum temperatures must be provided together")
    if temp_min is not None and temp_max is not None:
        if temp_min >= temp_max:
            raise ValidationError(f"Minimum temperature ({temp_min}°C) must be less than maximum temperature ({temp_max}°C)")
        if enforce_tenth_precision:
            for val, label in ((temp_min, "Minimum temperature"), (temp_max, "Maximum temperature")):
                scaled = Decimal(str(val)) * Decimal("10")
                if scaled != scaled.to_integral_value():
                    raise ValidationError(f"{label} must use 0.1°C precision")


def validate_date_not_future(d: date, field_name: str = "date") -> date:
    today = ist_today()
    if d > today:
        raise ValidationError(f"{field_name} cannot be in the future")
    return d


def validate_date_not_past_ist(d: date, field_name: str = "date") -> date:
    today = ist_today()
    if d < today:
        raise ValidationError(f"{field_name} ({d}) cannot be earlier than today ({today} IST)")
    return d


def validate_date_order(start_d: date, end_d: date, start_name: str = "start", end_name: str = "end") -> None:
    if end_d < start_d:
        raise ValidationError(f"{end_name} ({end_d}) cannot be earlier than {start_name} ({start_d})")


def validate_patch_payload(
    update_data: dict,
    *,
    required_fields: set[str],
    nullable_fields: set[str] | None = None,
    string_fields: dict[str, tuple[int, int]] | None = None,
) -> dict:
    """Validate partial PATCH inputs, distinguishing omitted, explicit null, and blank strings."""
    if not update_data:
        raise ValidationError("No valid fields to update")
    nullable = nullable_fields or set()
    cleaned = dict(update_data)
    for key, value in list(cleaned.items()):
        if value is None:
            if key in required_fields or key not in nullable:
                raise ValidationError(f"{key} cannot be null")
            continue
        if string_fields and key in string_fields:
            min_len, max_len = string_fields[key]
            if key in nullable and isinstance(value, str) and not value.strip():
                cleaned[key] = None
            else:
                cleaned[key] = strip_string(value, field_name=key, min_length=min_len, max_length=max_len)
    return cleaned
