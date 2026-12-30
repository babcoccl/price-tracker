from umbrella.api.deps import secrets_equal


def test_secrets_equal_rejects_non_ascii_input_without_raising():
    assert not secrets_equal("secret-ä", "secret-key")
    assert secrets_equal("secret-key", "secret-key")
