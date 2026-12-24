"""The assistant's routes and functions, split by topic.

Loading this module loads all parts in the order of their routes: assistant_base (router, shared state),
assistant_turn_texts, assistant_providers, assistant_model_context, assistant_persona,
assistant_sessions, assistant_chat_run, assistant_special_turns, assistant_turn_prepare,
assistant_chat_routes.
Every former name of this module stays available here; other modules read shared names such as
SessionLocal or _owner_preferences from here at run time.
"""

from fastapi import HTTPException  # noqa: F401 - the former names of this module stay available
from myai.base.database import (  # noqa: F401 - the former names of this module stay available
    ModelEndpoint,
    SessionLocal,
    Session,
    ChatMessage,
)
from myai.engine.auth_helpers import require_privilege  # noqa: F401 - the former names of this module stay available
from myai.product_profile import load_product_profile  # noqa: F401 - the former names of this module stay available
from myai.assistant_base import (  # noqa: F401 - the former names of this module stay available
    router,
    _lock,
    _pending,
    _active_sessions,
    _active_client_turns,
    _owner,
    _owner_preferences,
)
from myai.assistant_turn_texts import (  # noqa: F401 - the former names of this module stay available
    _usage_receipt,
    _safe_model_error,
    MAX_MESSAGE_CHARS,
    TOO_LONG,
    LIMIT_REPLY,
    LIMIT_REPLY_EN,
)
from myai.assistant_providers import (  # noqa: F401 - the former names of this module stay available
    _PRODUCT_PROFILE,
    _PROFILE_PROVIDERS,
    _ORIGINAL_ADVANCED,
    _ADVANCED,
    _PROVIDER_SPECS,
    PROVIDERS,
    _endpoint_id,
    _valid_base_url,
    _models,
    _canonicalize_old_openai,
    read_provider,
    _public_provider,
    _request_model,
    _with_context_window,
    providers,
    _checked_key,
    _proposed_endpoint,
    _save,
    save_provider,
    KEY_REJECTED_HEADER,
    KEY_NOT_CHECKED,
    list_provider_models,
    _openrouter_account,
    _setup_error,
    delete_provider,
)
from myai.assistant_model_context import (  # noqa: F401 - the former names of this module stay available
    _utc,
    _message_dict,
    _research_model_context,
    _require_writable_chat,
    _history,
    _selected_context,
    _history_for_model,
    SMALL_MEMORY_COUNT,
    SMALL_MEMORY_CHARS,
    SMALL_MEMORY_LABEL,
    _small_memory_rest,
    _relevant_saved_context,
    _saved_context_revision,
    _context_while_connected,
    _await_connected,
    _model_unchanged,
    _compact_requested,
    context_status,
    set_context_window,
    compact_session,
)
from myai.assistant_persona import (  # noqa: F401 - the former names of this module stay available
    _clean_persona,
    get_persona,
    set_persona,
    expand_persona,
    save_persona_template,
    _PERSONA_MODELS,
    get_persona_models,
    set_persona_model,
    delete_persona_template,
)
from myai.assistant_sessions import (  # noqa: F401 - the former names of this module stay available
    search_conversations,
    session_available,
    _client_turn_message_id,
    _turn_receipt,
    saved_turn,
    session_history,
    follow_up_report,
    branch_chat,
    show_version,
    _message_path,
    message_deletion,
    delete_message,
    sessions,
    _before_page,
    _read_page,
)
from myai.photo_chat import save_search  # noqa: F401 - registers its route
from myai.assistant_chat_run import _start_chat  # noqa: F401 - the former names of this module stay available
from myai.assistant_special_turns import (  # noqa: F401 - the former names of this module stay available
    _start_self_report,
    _start_literature,
)
from myai.assistant_turn_prepare import (  # noqa: F401 - the former names of this module stay available
    _turn_persona,
    _chat_turn,
    _prepared_turn,
)
from myai.assistant_chat_routes import (  # noqa: F401 - the former names of this module stay available
    create_session,
    prepare,
    execute,
    stop_session,
    chat,
)
