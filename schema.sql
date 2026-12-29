CREATE TABLE IF NOT EXISTS employees (
    id integer PRIMARY KEY,
    name text NOT NULL,
    department text NOT NULL
);

CREATE SCHEMA IF NOT EXISTS auth;

CREATE TABLE IF NOT EXISTS auth.users (
    username text PRIMARY KEY,
    hashed_password text NOT NULL,
    role text NOT NULL CHECK (role IN ('analyst', 'admin')),
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS audit.chat_sessions (
    id uuid PRIMARY KEY,
    username text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit.messages (
    id bigserial PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES audit.chat_sessions(id),
    username text NOT NULL,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL,
    route text,
    route_method text,
    cached boolean NOT NULL DEFAULT false,
    latency_ms integer,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_messages_session
    ON audit.messages(session_id, created_at);

CREATE INDEX IF NOT EXISTS idx_audit_messages_user
    ON audit.messages(username, created_at);
