"""LLM config contract: deepseek default, OpenAI-compatible, graceful disable, no key leaks."""

from paper_agent.config import load_limits, load_llm_config


def test_deepseek_default_enabled():
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test-123"})
    assert cfg.provider == "deepseek"
    assert cfg.model == "deepseek-v4-pro"
    assert cfg.base_url == "https://api.deepseek.com/v1"
    assert cfg.enabled is True
    assert cfg.temperature == 0.0


def test_no_key_disabled():
    cfg = load_llm_config(env={})
    assert cfg.enabled is False
    assert "key" in cfg.disable_reason


def test_openai_compat():
    cfg = load_llm_config(
        env={
            "LLM_PROVIDER": "openai",
            "OPENAI_API_KEY": "sk-oai",
            "PAPER_AGENT_MODEL": "gpt-test",
            "OPENAI_BASE_URL": "https://proxy.example/v1",
        }
    )
    assert cfg.provider == "openai"
    assert cfg.enabled is True
    assert cfg.model == "gpt-test"
    assert cfg.base_url == "https://proxy.example/v1"


def test_key_not_in_repr():
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-secret-xyz"})
    assert "sk-secret-xyz" not in repr(cfg)


def test_new_limits_defaults():
    lim = load_limits(env={})
    assert lim.quote_max_chars == 300
    assert lim.max_claims_per_paper == 15
    assert lim.llm_max_calls_per_paper == 2
    assert lim.max_pdf_bytes == 50_000_000