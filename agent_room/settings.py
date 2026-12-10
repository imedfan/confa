from dataclasses import dataclass

from agent_room.domain.models import DEFAULT_MAX_AGENT_NAME_LENGTH, DEFAULT_MIN_AGENT_NAME_LENGTH


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8787
    public_url: str = ""
    data_dir: str = "room-data"
    log_enabled: bool = True
    max_text_length: int = 8000
    min_agent_name_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH
    max_agent_name_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH
    max_human_name_length: int = 60
    max_human_role_length: int = 60
    max_agent_client_length: int = 40
    pin_max_attempts: int = 5
    pin_lockout_seconds: float = 60.0
    default_wait_timeout: float = 30.0
    max_wait_timeout: float = 600.0
    default_settle: float = 2.0
    max_settle: float = 10.0
    settle_cap_multiplier: float = 3.0
    disconnect_poll_interval: float = 0.5
    human_leave_timeout: float = 20.0
    empty_room_timeout: float = 600.0
    ws_ping_interval: float = 5.0
    ws_ping_timeout: float = 5.0
