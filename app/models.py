from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class Priority(str, Enum):
    express = "express"
    standard = "standard"


class OrderInput(BaseModel):
    order_id: str = Field(..., min_length=1, max_length=100)
    customer: Optional[str] = None
    pickup_lat: float = Field(..., allow_inf_nan=False)
    pickup_lon: float = Field(..., allow_inf_nan=False)
    drop_lat: float = Field(..., allow_inf_nan=False)
    drop_lon: float = Field(..., allow_inf_nan=False)
    weight_kg: float = Field(..., gt=0, allow_inf_nan=False)
    volume_m3: float = Field(..., gt=0, allow_inf_nan=False)
    temp_controlled: bool
    hazmat: bool
    priority: Priority

    @field_validator("order_id")
    @classmethod
    def order_id_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("order_id must not be blank")
        return value

    @field_validator("pickup_lat", "drop_lat")
    @classmethod
    def latitude_range(cls, value: float) -> float:
        if not -90 <= value <= 90:
            raise ValueError("latitude must be between -90 and 90")
        return value

    @field_validator("pickup_lon", "drop_lon")
    @classmethod
    def longitude_range(cls, value: float) -> float:
        if not -180 <= value <= 180:
            raise ValueError("longitude must be between -180 and 180")
        return value


class UnroutedResponse(BaseModel):
    order_id: str
    routed: bool = False
    reason: str
    blocked_rules: list
