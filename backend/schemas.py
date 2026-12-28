from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    age: int = Field(ge=13, le=100)
    gender: str = Field(pattern="^(male|female|non_binary|prefer_not_to_say)$")
    city: str | None = Field(default=None, max_length=120)

    @field_validator("name", "city", mode="before")
    @classmethod
    def strip_name(cls, value):
        return value.strip() if isinstance(value, str) else value


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


class AlertRequest(BaseModel):
    product_id: int
    # allow_inf_nan=False: an Infinity target was stored and then broke every later /api/alerts response.
    target_price: float = Field(gt=0, le=10_000_000, allow_inf_nan=False)


class CompareRequest(BaseModel):
    # Two or three basket lines; each line's ids are the same product on different stores.
    lines: list[list[int]] = Field(min_length=2, max_length=3)


class BasketRequest(BaseModel):
    # Each line is one basket item; its ids are the same product on different stores.
    # product_ids (one id per line) is still accepted for older clients.
    lines: list[list[int]] = Field(default_factory=list, max_length=50)
    product_ids: list[int] = Field(default_factory=list, max_length=50)


class ChatContext(BaseModel):
    """What the last answer was about, sent back so "on Zepto?" is understood."""
    topic: str = Field(min_length=1, max_length=200)
    goal: Literal["cheapest", "value", "rated", "deals", "stores", "check", "wait", "drop", "history", "dearest"] = "cheapest"
    stores: list[Literal["Amazon", "Flipkart", "BlinkIt", "Zepto"]] = Field(default_factory=list, max_length=4)
    low: float | None = Field(default=None, ge=0, le=100_000_000)
    high: float | None = Field(default=None, ge=0, le=100_000_000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=500)
    context: ChatContext | None = None


class ProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=2, max_length=120)
    age: int | None = Field(default=None, ge=13, le=100)
    gender: str | None = Field(default=None, pattern="^(male|female|non_binary|prefer_not_to_say)$")


AVATAR_COLORS = ("blue", "violet", "green", "amber", "rose", "slate")
SORT_ORDERS = ("relevance", "value", "price-asc", "price-desc", "rating", "discount")


class PreferencesUpdate(BaseModel):
    avatar_color: Literal["blue", "violet", "green", "amber", "rose", "slate"] | None = None
    preferred_stores: list[str] | None = Field(default=None, max_length=10)
    default_sort: Literal["relevance", "value", "price-asc", "price-desc", "rating", "discount"] | None = None
    in_stock_only: bool | None = None
    city: str | None = Field(default=None, min_length=1, max_length=120)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class AccountDeleteRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class RecommendationInteractionRequest(BaseModel):
    search_query: str = Field(default="", max_length=500)
    product_name: str = Field(min_length=1, max_length=500)
    brand: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=200)
    platform: str = Field(min_length=1, max_length=100)


class NightlyRefreshUpdate(BaseModel):
    enabled: bool


class RoleUpdateRequest(BaseModel):
    role: Literal["user", "admin"]
