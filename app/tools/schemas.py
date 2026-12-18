"""Shared request and response types for the domain HTTP boundary."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

ServiceId = Literal["upload", "search", "auth"]
TicketId = Annotated[str, Field(pattern=r"^T[0-9]{1,20}$")]
ProposalId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class AccountArgs(Contract):
    pass


class StatusArgs(Contract):
    service_id: ServiceId


class TicketArgs(Contract):
    ticket_id: TicketId


class Draft(StatusArgs):
    subject: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=2000)
    priority: Literal["P1", "P2", "P3"]


class Account(Contract):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int = Field(ge=0)
    storage_limit_gib: int = Field(ge=0)


class ServiceStatus(StatusArgs):
    region: str
    status: str
    incident_id: str | None
    description: str


class Ticket(Draft):
    ticket_id: TicketId
    user_id: str
    tenant_id: str
    status: str
