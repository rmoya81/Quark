def is_valid_email(address: str) -> bool:
    """A deliberately simple check: local@domain.tld with no spaces."""
    if " " in address or "@" not in address:
        return False
    if address.count("@") != 1:
        return False
    local, _, domain = address.partition("@")
    if not local:
        return False
    return "." in domain and not domain.startswith(".") and not domain.endswith(".")
