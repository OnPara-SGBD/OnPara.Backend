from typing import Literal

from pydantic import BaseModel

Status = Literal["ok", "error"]


class HealthOut(BaseModel):
    api: Status
    redis: Status
    postgres: Status
