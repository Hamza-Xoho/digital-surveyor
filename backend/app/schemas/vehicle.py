import uuid

from pydantic import BaseModel


class VehicleProfileCreate(BaseModel):
    name: str
    vehicle_class: str
    width_m: float
    length_m: float
    height_m: float
    weight_kg: int
    turning_radius_m: float
    mirror_width_m: float = 0.25
    wheelbase_m: float | None = None
    axle_weight_kg: int | None = None
    height_margin_m: float = 0.15
    gradient_amber_pct: float = 12
    gradient_red_pct: float = 18
    width_clearance_m: float = 0.30
    licence_category: str | None = None


class VehicleProfileRead(VehicleProfileCreate):
    id: uuid.UUID

    class Config:
        from_attributes = True


class VehicleProfileList(BaseModel):
    data: list[VehicleProfileRead]
    count: int
