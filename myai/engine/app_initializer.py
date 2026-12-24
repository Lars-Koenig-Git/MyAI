# src/app_initializer.py
"""Initialize all application components and dependencies."""

import os
import logging
from typing import Dict, Any

from myai.engine.constants import (
    DATA_DIR,
    PERSONAL_DIR,
    RUNBOOK_DIR,
    UPLOAD_DIR,
    SESSIONS_FILE,
    DEFAULT_HOST,
    OPENAI_API_KEY,
)
from myai.engine.memory import MemoryManager
from myai.engine.memory_provider import MemoryProviderRegistry, NativeMemoryProvider
from myai.services.memory.skills import SkillsManager
from myai.base.session_manager import SessionManager
from myai.base.models import set_session_manager
from myai.engine.personal_docs import PersonalDocsManager
from myai.engine.api_key_manager import APIKeyManager
from myai.engine.preset_manager import PresetManager
from myai.engine.model_discovery import ModelDiscovery
from myai.engine.upload_handler import UploadHandler
from myai.engine.tool_utils import set_upload_handler
from myai.services.search import update_search_config

logger = logging.getLogger(__name__)


def create_directories():
    """Create necessary directories if they don't exist."""
    for directory in (DATA_DIR, PERSONAL_DIR, RUNBOOK_DIR, UPLOAD_DIR):
        os.makedirs(directory, exist_ok=True)


def initialize_managers(base_dir: str) -> Dict[str, Any]:
    """
    Initialize all manager and handler instances.

    Args:
        base_dir: Base directory path
    Returns:
        Dictionary containing all initialized components
    """
    # Create directories first
    create_directories()

    # Initialize core managers
    memory_manager = MemoryManager(DATA_DIR)
    skills_manager = SkillsManager(DATA_DIR)
    session_manager = SessionManager(SESSIONS_FILE)
    set_session_manager(session_manager)  # Enable Session.add_message() persistence
    upload_handler = UploadHandler(base_dir, UPLOAD_DIR)
    session_manager.upload_handler = upload_handler
    set_upload_handler(upload_handler)
    personal_docs_manager = PersonalDocsManager(PERSONAL_DIR)
    api_key_manager = APIKeyManager(DATA_DIR)
    preset_manager = PresetManager(DATA_DIR)

    memory_provider_registry = MemoryProviderRegistry(
        [
            NativeMemoryProvider(memory_manager),
        ]
    )

    # Initialize model discovery
    model_discovery = ModelDiscovery(DEFAULT_HOST, OPENAI_API_KEY)

    # Load and apply saved API keys
    saved_keys = api_key_manager.load()
    if "brave" in saved_keys:
        update_search_config(api_key=saved_keys["brave"])
        logger.info("Loaded Brave API key from saved configuration")

    return {
        "memory_manager": memory_manager,
        "memory_provider_registry": memory_provider_registry,
        "skills_manager": skills_manager,
        "session_manager": session_manager,
        "upload_handler": upload_handler,
        "personal_docs_manager": personal_docs_manager,
        "api_key_manager": api_key_manager,
        "preset_manager": preset_manager,
        "model_discovery": model_discovery,
    }
