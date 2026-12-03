from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    # No default: the API must not start against a guessable local password.
    database_url: str
    inference_url: str = "http://127.0.0.1:8001"
    redis_cache_url: str = ""
    demo_image_dir: str = Field(default="", validation_alias="VI_DEMO_IMAGE_DIR")
    training_image_dir: str = Field(default="", validation_alias="VI_TRAINING_IMAGE_DIR")
    training_run_dir: str = Field(default="", validation_alias="VI_TRAINING_RUN_DIR")
    max_active_trainings_per_org: int = Field(
        default=2, ge=1, validation_alias="VI_MAX_ACTIVE_TRAININGS"
    )
    org_storage_limit_gib: float = Field(default=20, gt=0, validation_alias="VI_ORG_STORAGE_GIB")
    api_docs: bool = Field(default=False, validation_alias="VI_API_DOCS")
    app_origin: str = "http://127.0.0.1:3000"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_from: str = ""
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
