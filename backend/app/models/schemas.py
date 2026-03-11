# =============================================================================
# Pydantic-only schemas (no database table)
# =============================================================================
# These are pure data-transfer objects used by the API layer for request /
# response serialisation.  They inherit from SQLModel (which itself inherits
# from Pydantic BaseModel) but do NOT have ``table=True``, so no database
# table is created for them.
# =============================================================================

from sqlmodel import Field, SQLModel


# Generic message response — used for simple status / error messages
# returned by endpoints (e.g. {"message": "Password updated"}).
class Message(SQLModel):
    message: str


# JSON payload returned by the /login/access-token endpoint.
class Token(SQLModel):
    access_token: str
    token_type: str = "bearer"


# Decoded contents of a JWT token.  ``sub`` (subject) holds the user's
# UUID as a string.
class TokenPayload(SQLModel):
    sub: str | None = None


# Schema for the "reset my password via email link" endpoint.
class NewPassword(SQLModel):
    token: str
    new_password: str = Field(min_length=8, max_length=128)
