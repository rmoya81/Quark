def is_valid_email(address: str) -> bool:
    """A deliberately simple check: local@domain.tld with no spaces."""
    if " " in address or "@" not in address:
        return False
    local, _, domain = address.rpartition("@")
    return "." in domain and not domain.startswith(".") and not domain.endswith(".")
