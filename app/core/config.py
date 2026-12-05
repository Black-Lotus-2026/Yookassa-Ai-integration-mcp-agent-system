from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    app_mode: Literal["demo", "yookassa_test"] = "demo"
    database_url: str = "postgresql+psycopg://operations:operations@127.0.0.1:5432/operations"
    cookie_secure: bool = False
    worker_interval_seconds: float = Field(5, gt=0)
    demo_password: SecretStr = SecretStr("demo-operations")

    neuraldeep_api_key: SecretStr = SecretStr("")
    neuraldeep_model: str = "qwen3.6-35b-a3b"
    neuraldeep_base_url: str = "https://api.neuraldeep.ru/v1"

    yookassa_mcp_token: SecretStr = SecretStr("")
    yookassa_test_organization: str = "studio"
    yookassa_test_shop_id: str = ""

    @model_validator(mode="after")
    def validate_test_shop(self):
        if self.app_mode == "yookassa_test":
            if not self.yookassa_test_shop_id or not self.yookassa_mcp_token.get_secret_value():
                raise ValueError("Для yookassa_test задайте YOOKASSA_TEST_SHOP_ID и YOOKASSA_MCP_TOKEN.")
            if self.demo_password.get_secret_value() == "demo-operations":
                raise ValueError("Для yookassa_test задайте собственный DEMO_PASSWORD перед первым заполнением БД.")
        return self
