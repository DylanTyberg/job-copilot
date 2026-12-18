"""Runtime settings, read from environment variables set by the CDK stacks."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    default_profile: str
    cognito_pool_id: str
    cognito_client_id: str
    secret_arn: str

    @property
    def cognito_region(self) -> str:
        # User pool ids look like "us-east-1_AbCdEfGhI"
        return self.cognito_pool_id.split("_", 1)[0]

    @property
    def cognito_issuer(self) -> str:
        return f"https://cognito-idp.{self.cognito_region}.amazonaws.com/{self.cognito_pool_id}"


def settings() -> Settings:
    return Settings(
        default_profile=os.environ.get("PROFILE_DEFAULT", "me"),
        cognito_pool_id=os.environ.get("COGNITO_USER_POOL_ID", ""),
        cognito_client_id=os.environ.get("COGNITO_CLIENT_ID", ""),
        secret_arn=os.environ.get("SECRET_ARN", ""),
    )
