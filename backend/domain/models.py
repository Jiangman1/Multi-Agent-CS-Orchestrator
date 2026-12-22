"""Validated external inputs and trusted actor; no arbitrary JSON into business ports."""
from dataclasses import dataclass
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    conversation_id: str | None = None
    parent_task_id: str | None = None


class ChatInput(Input):
    message: str = Field(min_length=1, max_length=4000)
    @model_validator(mode='after')
    def nonblank(self):
        if not self.message.strip(): raise ValueError('消息不能为空白')
        return self


class HandoffInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    task_id: str = Field(min_length=1, max_length=200)
    version: int = Field(ge=1, le=2147483647)
    reason: Literal['operator_requested','customer_requested','evidence_insufficient']


class WithdrawInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int = Field(ge=1, le=2147483647)
    reason: str = Field(min_length=1, max_length=500)
    @model_validator(mode='after')
    def nonblank(self):
        if not self.reason.strip(): raise ValueError('撤回原因不能为空白')
        return self


class DecisionInput(Input):
    decision: Literal['approved','rejected']
    version: int = Field(ge=1, le=2147483647)
    comment: str | None = Field(default=None, max_length=500)
    @model_validator(mode='after')
    def reason_required(self):
        if self.comment is not None and not self.comment.strip() and self.decision=='approved': self.comment=None
        if self.decision=='rejected' and (self.comment is None or not self.comment.strip()): raise ValueError('拒绝必须填写理由')
        return self


class ClaimInput(Input):
    version: int = Field(ge=1, le=2147483647)


@dataclass(frozen=True, slots=True)
class Actor:
    """Trusted server context; never supplied from body or a tenant request header."""
    user_id: str
    tenant_id: str
    role: Literal['customer','agent','supervisor']
    data_scope: tuple[str, ...] = ()
    max_approval_minor: int = 0
    department: str = '服务中心'
    async def as_store(self): return dict(user_id=self.user_id,tenant_id=self.tenant_id,role=self.role,data_scope=self.data_scope,max_approval_minor=self.max_approval_minor,department=self.department)
