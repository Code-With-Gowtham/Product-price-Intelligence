from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    age: int = Field(ge=13, le=100)
    gender: str = Field(pattern="^(male|female|non_binary|prefer_not_to_say)$")


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


class AlertRequest(BaseModel):
    product_id: int
    target_price: float = Field(gt=0)


class BasketRequest(BaseModel):
    product_ids: list[int] = Field(min_length=1)


class RecommendationInteractionRequest(BaseModel):
    search_query: str = Field(default="", max_length=500)
    product_name: str = Field(min_length=1, max_length=500)
    brand: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=200)
    platform: str = Field(min_length=1, max_length=100)
