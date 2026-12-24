import os

import httpx2
import streamlit as st


API_URL = os.getenv("API_URL", "http://127.0.0.1:8005").rstrip("/")


def render_message(message):
    st.markdown(message["content"])
    reply = message.get("response")
    if not reply:
        return

    route = reply["route"]
    route_method = reply["route_method"]
    cache_label = " · Cached" if reply.get("cached") else ""
    st.caption(f"{route.capitalize()} · Routing: {route_method}{cache_label}")
    standalone = reply.get("standalone_question")
    if standalone and message.get("question") and standalone != message["question"]:
        st.caption(f"Interpreted as: {standalone}")
    validation = reply.get("validation") or {}
    for warning in validation.get("warnings", []):
        st.warning(warning)

    if reply.get("sources"):
        st.markdown("**Policy sources**")
        for source in reply["sources"]:
            citation = f"{source['document']} — {source['section']}"
            if source.get("page") is not None:
                citation += f" (page {source['page']})"
            st.caption(citation)

    if reply.get("sql"):
        with st.expander("SQL and database results", expanded=True):
            st.code(reply["sql"], language="sql")
            if reply.get("rows"):
                st.dataframe(reply["rows"], hide_index=True)
            else:
                st.info("No matching rows.")


st.set_page_config(page_title="Enterprise AI Operations Copilot", layout="wide")
st.title("Enterprise AI Operations Copilot")

try:
    response = httpx2.get(f"{API_URL}/health", timeout=3)
    response.raise_for_status()
    st.sidebar.success("Backend connected")
except httpx2.HTTPError:
    st.sidebar.error("Backend unavailable")


with st.sidebar:
    st.header("Sign in")

    if st.session_state.get("token"):
        if st.button("Log out"):
            st.session_state.clear()
            st.rerun()
        try:
            response = httpx2.get(
                f"{API_URL}/me",
                headers={"Authorization": f"Bearer {st.session_state.token}"},
                timeout=5,
            )
            if response.status_code == 401:
                st.session_state.clear()
                st.rerun()
            response.raise_for_status()
            profile = response.json()
            st.session_state.username = profile["username"]
            st.session_state.role = profile["role"]
            st.success(f"Signed in as {profile['username']}")
            st.caption(f"Role: {profile['role']}")
        except (httpx2.HTTPError, ValueError, KeyError, TypeError):
            st.error("Unable to verify your session. Please try again.")
            st.stop()
    else:
        with st.form("login", clear_on_submit=True):
            username = st.text_input("Username", value="analyst")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Log in")

        if submitted:
            if not username.strip() or not password:
                st.error("Enter your username and password.")
            else:
                try:
                    response = httpx2.post(
                        f"{API_URL}/login",
                        json={"username": username.strip(), "password": password},
                        timeout=5,
                    )
                    if response.status_code == 401:
                        st.error("Invalid credentials.")
                    else:
                        response.raise_for_status()
                        token = response.json()["access_token"]
                        if not isinstance(token, str) or not token:
                            raise ValueError("Missing access token")
                        st.session_state.token = token
                        st.session_state.username = username.strip()
                        st.rerun()
                except (httpx2.HTTPError, ValueError, KeyError, TypeError):
                    st.error("Sign-in failed. Please try again.")


if not st.session_state.get("token"):
    st.info("Sign in to start chatting.")
    st.stop()

st.session_state.setdefault("messages", [])
if st.sidebar.button("New conversation"):
    st.session_state.messages = []
    st.session_state.pop("session_id", None)
    st.rerun()

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        render_message(message)

question = st.chat_input("Ask about employees or company policies", max_chars=500)
if question:
    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)

    with st.chat_message("assistant"):
        try:
            with st.spinner("Preparing your answer..."):
                response = httpx2.post(
                    f"{API_URL}/chat",
                    headers={"Authorization": f"Bearer {st.session_state.token}"},
                    json={"question": question, "session_id": st.session_state.get("session_id")},
                    timeout=120,
                )
            if response.status_code == 401:
                st.session_state.clear()
                st.rerun()
            response.raise_for_status()
            reply = response.json()
            answer = reply["answer"]
            st.session_state.session_id = reply["session_id"]
            message = {"role": "assistant", "content": answer, "response": reply, "question": question}
            st.session_state.messages.append(message)
            render_message(message)
        except (httpx2.HTTPError, ValueError, KeyError, TypeError):
            answer = "Unable to get an answer. Please try again."
            st.session_state.messages.append({"role": "assistant", "content": answer})
            st.error(answer)
