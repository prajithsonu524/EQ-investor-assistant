from __future__ import annotations

import re
import sqlite3
import uuid
from contextlib import contextmanager
from typing import Generator

import streamlit as st
from dotenv import load_dotenv

import dal
from agent import run_agent_turn
from config import SOURCE_FOOTER_MARKER

load_dotenv()

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DB_PATH: str = "chat_history.db"
TITLE_MAX_LEN: int = 45  # chars — truncated from first user message

# ---------------------------------------------------------------------------
# DB context manager
# ---------------------------------------------------------------------------


@contextmanager
def _db() -> Generator[sqlite3.Connection, None, None]:
    """Short-lived SQLite connection; commits and closes on exit."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row  # lets us access columns by name
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Schema bootstrap
# ---------------------------------------------------------------------------


def _init_db() -> None:
    """
    Create tables and indexes if they don't exist. Fully idempotent.

    The legacy `chat_logs` table (from the single-session design) is left
    untouched so no existing data is lost on upgrade.
    """
    with _db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id   TEXT PRIMARY KEY,
                investor_id  TEXT NOT NULL,
                title        TEXT NOT NULL DEFAULT 'New Chat',
                created_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at   DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id   TEXT    NOT NULL,
                investor_id  TEXT    NOT NULL,
                role         TEXT    NOT NULL,
                content      TEXT    NOT NULL,
                timestamp    DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_investor
                ON chat_sessions (investor_id, updated_at DESC);

            CREATE INDEX IF NOT EXISTS idx_messages_session
                ON chat_messages (session_id, id ASC);
            """
        )


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------


def _create_session(investor_id: str) -> str:
    """
    Insert a new session row for *investor_id* and return its UUID.

    The title defaults to 'New Chat'; it is updated to the first user
    message (truncated) once the LP types their opening prompt.
    """
    session_id = str(uuid.uuid4())
    with _db() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (session_id, investor_id, title) VALUES (?, ?, 'New Chat')",
            (session_id, investor_id),
        )
    return session_id


def _list_sessions(investor_id: str) -> list[dict]:
    """
    Return all sessions for *investor_id*, most-recently-updated first.

    Each dict: {session_id, title, created_at, updated_at, message_count}
    """
    with _db() as conn:
        cursor = conn.execute(
            """
            SELECT
                s.session_id,
                s.title,
                s.created_at,
                s.updated_at,
                COUNT(m.id) AS message_count
            FROM chat_sessions s
            LEFT JOIN chat_messages m USING (session_id)
            WHERE s.investor_id = ?
            GROUP BY s.session_id
            ORDER BY s.updated_at DESC, s.created_at DESC
            """,
            (investor_id,),
        )
        return [dict(row) for row in cursor.fetchall()]


def _load_session_messages(session_id: str) -> list[dict[str, str]]:
    """
    Return all messages for *session_id* in chronological order.

    Returns: [{role, content}, ...]
    """
    with _db() as conn:
        cursor = conn.execute(
            "SELECT role, content FROM chat_messages "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        )
        return [{"role": row["role"], "content": row["content"]} for row in cursor.fetchall()]


def _save_message(
    session_id: str, investor_id: str, role: str, content: str
) -> None:
    """
    Append a message to *session_id* and bump the session's updated_at.

    Both writes happen in one transaction — the session list in the sidebar
    will re-order correctly even without a separate UPDATE query.
    """
    with _db() as conn:
        conn.execute(
            "INSERT INTO chat_messages (session_id, investor_id, role, content) "
            "VALUES (?, ?, ?, ?)",
            (session_id, investor_id, role, content),
        )
        conn.execute(
            "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
            (session_id,),
        )


def _update_session_title(session_id: str, title: str) -> None:
    """Set the human-readable title of *session_id*."""
    with _db() as conn:
        conn.execute(
            "UPDATE chat_sessions SET title = ? WHERE session_id = ?",
            (title, session_id),
        )


def _delete_session(session_id: str) -> None:
    """Delete a session and all its messages (scoped, irreversible)."""
    with _db() as conn:
        conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM chat_sessions  WHERE session_id = ?", (session_id,))


def _delete_all_sessions(investor_id: str) -> None:
    """Delete every session (and messages) belonging to *investor_id*."""
    with _db() as conn:
        conn.execute(
            "DELETE FROM chat_messages WHERE investor_id = ?", (investor_id,)
        )
        conn.execute(
            "DELETE FROM chat_sessions  WHERE investor_id = ?", (investor_id,)
        )


# ---------------------------------------------------------------------------
# Gemini history helper
# ---------------------------------------------------------------------------


def _strip_source_footer(text: str) -> str:
    """
    Remove the deterministic "Sources" footer from a stored assistant message.

    The footer is presentation-only; replaying it into the model's context on a
    continued/reloaded session would invite the model to imitate or duplicate it.
    """
    return text.split(SOURCE_FOOTER_MARKER, 1)[0].rstrip()


def _to_gemini_history(display_messages: list[dict[str, str]]) -> list[dict]:
    """Map display-format messages → Gemini Content format."""
    return [
        {
            "role": "model" if msg["role"] == "assistant" else "user",
            "parts": [
                {
                    "text": _strip_source_footer(msg["content"])
                    if msg["role"] == "assistant"
                    else msg["content"]
                }
            ],
        }
        for msg in display_messages
    ]


# ---------------------------------------------------------------------------
# Session state helpers
# ---------------------------------------------------------------------------


def _activate_session(session_id: str) -> None:
    """
    Load *session_id*'s messages into session state and set it as active.

    Called on session-list click, "New Chat", and investor auto-select.
    """
    messages = _load_session_messages(session_id)
    st.session_state.current_session_id = session_id
    st.session_state.display_messages = messages
    st.session_state.conversation_history = _to_gemini_history(messages)


def _derive_title(text: str) -> str:
    """Derive a session title from the first user message."""
    stripped = text.strip().replace("\n", " ")
    if len(stripped) <= TITLE_MAX_LEN:
        return stripped
    return stripped[:TITLE_MAX_LEN].rstrip() + "…"


# ---------------------------------------------------------------------------
# Page config (must precede all st.* calls)
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="EquiTie Investor Assistant",
    page_icon="💼",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    section[data-testid="stSidebar"] div.stButton:first-of-type button[kind="primary"] {
        background-color: #28a745;
        border-color: #28a745;
        color: white;
    }
    section[data-testid="stSidebar"] div.stButton:first-of-type button[kind="primary"]:hover {
        background-color: #218838;
        border-color: #1e7e34;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

_init_db()

# ---------------------------------------------------------------------------
# Session state initialisation
# ---------------------------------------------------------------------------


def _init_session_state() -> None:
    defaults: dict = {
        "current_investor_id": None,
        "current_session_id": None,
        "display_messages": [],
        "conversation_history": [],
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


_init_session_state()

# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------


def _render_sidebar() -> str:
    """
    Render the sidebar and return the active investor_id.

    Sidebar layout:
        [Investor dropdown]
        [Profile card]
        ─────────────────
        [+ New Chat]
        [Session list — most recent first]
        ─────────────────
        [🗑 Delete all chats]
    """
    with st.sidebar:
        st.title("EquiTie")
        st.caption("Investor Portal — Demo Mode")
        st.divider()

        # ── Investor selector ──────────────────────────────────────────────
        investors = dal.load_investors()
        investors_sorted = investors.sort_values("investor_name").reset_index(drop=True)
        display_options = [
            f"{row['investor_name']} ({row['investor_id']})"
            for _, row in investors_sorted.iterrows()
        ]
        id_map: dict[str, str] = {
            f"{row['investor_name']} ({row['investor_id']})": row["investor_id"]
            for _, row in investors_sorted.iterrows()
        }
        selected_display = st.selectbox(
            "Select Investor",
            options=display_options,
            index=0,
            help="In production this is replaced by OAuth / SSO.",
        )
        selected_id = id_map[selected_display]

        # ── Multi-tenant isolation gate ────────────────────────────────────
        if selected_id != st.session_state.current_investor_id:
            # Wipe all in-memory state before touching anything else
            st.session_state.display_messages = []
            st.session_state.conversation_history = []
            st.session_state.current_session_id = None
            st.session_state.current_investor_id = selected_id

            # Auto-load the most recent session if one exists
            sessions = _list_sessions(selected_id)
            if sessions:
                _activate_session(sessions[0]["session_id"])

        # ── Profile card ───────────────────────────────────────────────────
        _render_investor_card(selected_id)
        st.divider()

        # ── New Chat button ────────────────────────────────────────────────
        if st.button("＋  New Chat", use_container_width=True, type="primary"):
            new_id = _create_session(selected_id)
            _activate_session(new_id)
            st.rerun()

        st.markdown("**Chats**")

        # ── Session list ───────────────────────────────────────────────────
        sessions = _list_sessions(selected_id)
        if not sessions:
            st.caption("No chats yet. Click **＋ New Chat** to start.")
        else:
            for sess in sessions:
                is_active = sess["session_id"] == st.session_state.current_session_id
                label = sess["title"]

                col_btn, col_del = st.columns([5, 1])
                with col_btn:
                    if st.button(
                        label,
                        key=f"sess_{sess['session_id']}",
                        use_container_width=True,
                        type="primary" if is_active else "secondary",
                        help=f"{sess['message_count']} messages · {sess['updated_at'][:16]}",
                    ):
                        _activate_session(sess["session_id"])
                        st.rerun()
                with col_del:
                    if st.button(
                        "✕",
                        key=f"del_{sess['session_id']}",
                        help="Delete this chat",
                    ):
                        _delete_session(sess["session_id"])
                        # If we deleted the active session, clear state
                        if sess["session_id"] == st.session_state.current_session_id:
                            st.session_state.current_session_id = None
                            st.session_state.display_messages = []
                            st.session_state.conversation_history = []
                            # Auto-load next most recent if any remain
                            remaining = _list_sessions(selected_id)
                            if remaining:
                                _activate_session(remaining[0]["session_id"])
                        st.rerun()

        # ── Footer ────────────────────────────────────────────────────────
        st.divider()
        if sessions and st.button(
            "🗑️  Delete all chats", use_container_width=True
        ):
            _delete_all_sessions(selected_id)
            st.session_state.current_session_id = None
            st.session_state.display_messages = []
            st.session_state.conversation_history = []
            st.rerun()

        st.caption("⚠️ Demo prototype. All data is synthetic.")
        st.caption("Report Date: **2026-06-25**")

    return selected_id


def _render_investor_card(investor_id: str) -> None:
    """Compact LP profile card."""
    try:
        profile = dal.get_investor_profile(investor_id)
    except Exception:
        return
    kyc_badge = "✅ Verified" if profile["kyc_status"] == "Verified" else "⏳ KYC Pending"
    st.markdown(f"**{profile['investor_name']}**")
    st.caption(
        f"{profile['investor_type']} · {profile['country']}\n\n"
        f"Currency: **{profile['reporting_currency']}** · {kyc_badge}\n\n"
        f"Deals: **{profile['deal_count']}** · Savviness: **{profile['tech_savviness']}**"
    )
    if profile["top_sectors"]:
        st.caption("Top sectors: " + ", ".join(profile["top_sectors"]))


# ---------------------------------------------------------------------------
# Chat rendering
# ---------------------------------------------------------------------------


def _safe_markdown(text: str) -> str:
    """
    Neutralise stray '$' so Streamlit's markdown does not treat currency output
    as LaTeX math. A single unmatched '$' opens a KaTeX span that swallows the
    rest of the line — turning "USD 25,000 ... 462,500" into garbled math and
    rendering tokens like ``\\rightarrow`` literally. Escaping every unescaped
    '$' to '\\$' prevents math mode entirely. (The agent is also instructed to
    emit "USD 1,234.00" rather than "$1,234"; this is defence in depth.)
    """
    return re.sub(r"(?<!\\)\$", r"\\$", text)


def _render_empty_state(investor_id: str) -> None:
    profile = dal.get_investor_profile(investor_id)
    name = profile["investor_name"].split()[0]
    st.markdown(f"### Welcome, {name}!")
    st.info(
        "You don't have any active investments on EquiTie yet. "
        "Once your first deal is allocated, I'll show you portfolio performance, "
        "upcoming capital calls, fee breakdowns, and more.\n\n"
        "Feel free to ask me anything about the platform or private equity!"
    )


def _render_no_session_prompt() -> None:
    """Shown in the main area when no session is active yet."""
    st.markdown("### Start a conversation")
    st.info(
        "Click **＋ New Chat** in the sidebar to begin a new conversation, "
        "or select a previous chat from the list."
    )


def _render_starter_prompts(investor_id: str) -> list[str]:
    profile = dal.get_investor_profile(investor_id)
    if profile["deal_count"] == 0:
        return [
            "What kind of investments does EquiTie offer?",
            "How does the private equity process work?",
        ]
    prompts = [
        "Give me a portfolio overview",
        "What are my upcoming capital calls and fees?",
        "What is my MOIC across all deals?",
        "Show me my transaction history",
        "Which of my investments has performed best?",
        "Do I have any fee discounts?",
    ]
    if profile["deal_count"] >= 3:
        prompts.append("Break down my portfolio by company")
    return prompts[:4]


def _render_chat_interface(investor_id: str, session_id: str) -> None:
    """
    Render the active session's messages and the chat input box.

    On first message in a session:
        - Persists the user prompt.
        - Derives and saves a human-readable session title from the prompt.
        - Calls the agent, persists the reply.
    On subsequent messages: same flow without title update.
    """
    # Render history
    for msg in st.session_state.display_messages:
        with st.chat_message(msg["role"]):
            st.markdown(_safe_markdown(msg["content"]))

    # Starter buttons only on a fresh (empty) session
    if not st.session_state.display_messages:
        profile = dal.get_investor_profile(investor_id)
        if profile["deal_count"] > 0:
            st.markdown("##### Quick questions to get started:")
            starters = _render_starter_prompts(investor_id)
            cols = st.columns(len(starters))
            for col, prompt in zip(cols, starters):
                if col.button(prompt, use_container_width=True):
                    _handle_user_message(investor_id, session_id, prompt)
                    st.rerun()

    if user_input := st.chat_input("Ask about your portfolio…"):
        _handle_user_message(investor_id, session_id, user_input)
        st.rerun()


# ---------------------------------------------------------------------------
# Message handling
# ---------------------------------------------------------------------------


def _handle_user_message(
    investor_id: str, session_id: str, user_message: str
) -> None:
    """
    Process one user turn: persist both sides, update session title, sync state.

    Sequence:
        1. If this is the first message in the session, derive + save title.
        2. Persist user message to DB immediately.
        3. Append to display_messages.
        4. Call run_agent_turn().
        5. Persist assistant reply to DB immediately.
        6. Append reply to display_messages.
        7. Sync conversation_history for the next turn.
    """
    is_first_message = len(st.session_state.display_messages) == 0

    # Step 1 — auto-title the session from the opening prompt
    if is_first_message:
        title = _derive_title(user_message)
        _update_session_title(session_id, title)

    # Step 2 & 3 — user message
    _save_message(session_id, investor_id, "user", user_message)
    st.session_state.display_messages.append({"role": "user", "content": user_message})

    # Step 4 — agent call
    with st.spinner("Thinking…"):
        try:
            reply_text, updated_history = run_agent_turn(
                investor_id=investor_id,
                conversation_history=st.session_state.conversation_history,
                user_message=user_message,
            )
        except EnvironmentError as exc:
            reply_text = (
                f"**Configuration error:** {exc}\n\n"
                "Please set `GOOGLE_API_KEY` in your `.env` file and restart."
            )
            updated_history = st.session_state.conversation_history
        except Exception as exc:
            reply_text = (
                f"**Unexpected error:** {exc}\n\n"
                "Please try again. If the issue persists, contact support."
            )
            updated_history = st.session_state.conversation_history

    # Step 5 & 6 — assistant reply
    _save_message(session_id, investor_id, "assistant", reply_text)
    st.session_state.display_messages.append({"role": "assistant", "content": reply_text})

    # Step 7 — keep Gemini history in sync
    st.session_state.conversation_history = updated_history


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    investor_id = _render_sidebar()
    profile = dal.get_investor_profile(investor_id)

    st.markdown("## EquiTie Investor Assistant")
    st.caption(
        f"Logged in as **{profile['investor_name']}** · "
        f"Reporting in **{profile['reporting_currency']}** · "
        f"Report date: 2026-06-25"
    )
    st.divider()

    # KYC pending banner
    if profile["kyc_status"] != "Verified":
        st.warning(
            "⏳ **KYC Pending** — Your identity verification is in progress. "
            "Some features may be limited until verification is complete.",
            icon="⚠️",
        )

    # Zero-holdings welcome (still allows chat)
    if profile["deal_count"] == 0:
        _render_empty_state(investor_id)

    # No active session yet → prompt the user to create one
    session_id = st.session_state.current_session_id
    if not session_id:
        _render_no_session_prompt()
        return

    _render_chat_interface(investor_id, session_id)


if __name__ == "__main__":
    main()
