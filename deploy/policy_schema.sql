CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS public.policy_sections (
    document text NOT NULL,
    section text NOT NULL,
    body text NOT NULL,
    page integer NOT NULL DEFAULT 0 CHECK (page >= 0),
    embedding vector(128) NOT NULL,
    PRIMARY KEY (document, section, page)
);

-- Upgrade an existing local preview index in place.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'policy_sections' AND column_name = 'page'
    ) THEN
        ALTER TABLE public.policy_sections ADD COLUMN page integer NOT NULL DEFAULT 0 CHECK (page >= 0);
        ALTER TABLE public.policy_sections DROP CONSTRAINT policy_sections_pkey;
        ALTER TABLE public.policy_sections ADD PRIMARY KEY (document, section, page);
    END IF;
END
$$;
ALTER TABLE public.policy_sections
ADD COLUMN IF NOT EXISTS semantic_embedding vector(768);

CREATE INDEX IF NOT EXISTS idx_policy_sections_semantic_hnsw
    ON public.policy_sections USING hnsw (semantic_embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS public.policy_documents (
    document text PRIMARY KEY,
    checksum text NOT NULL,
    num_pages integer NOT NULL DEFAULT 0 CHECK (num_pages >= 0),
    num_sections integer NOT NULL DEFAULT 0 CHECK (num_sections >= 0),
    uploaded_by text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
