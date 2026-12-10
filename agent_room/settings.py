from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8787
    public_url: str = ""
    data_dir: str = "room-data"
    default_budget: int = 40
    max_text_length: int = 8000
    max_title_length: int = 120
    max_goal_length: int = 2000
    max_about_length: int = 300
    default_wait_timeout: float = 30.0
    max_wait_timeout: float = 600.0
    default_settle: float = 2.0
    max_settle: float = 10.0
    settle_cap_multiplier: float = 3.0
    disconnect_poll_interval: float = 0.5
