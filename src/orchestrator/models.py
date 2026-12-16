"""Ticket domain models, shared by every TicketSource implementation."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class Comment(BaseModel):
    author: str
    timestamp: datetime
    body: str


class TicketFields(BaseModel):
    summary: str
    description: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    status: str
    labels: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)


class Ticket(BaseModel):
    key: str
    fields: TicketFields
    comments: list[Comment] = Field(default_factory=list)


class PlanFile(BaseModel):
    path: str
    reason: str


class Plan(BaseModel):
    understanding: str
    files: list[PlanFile] = Field(default_factory=list)
    conventions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    validation_approach: str
