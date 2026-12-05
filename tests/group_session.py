def enter_group(client, path):
    """Enter a group created with password gruppa."""
    slug = _slug(path)
    response = client.post("/inn", data={"group": slug, "password": "gruppa"})
    if response.status_code != 302:
        raise AssertionError((path, response.status_code, response.get_data(as_text=True)))
    return response


def _slug(path):
    text = path.split("?", 1)[0].split("#", 1)[0]
    if "://" in text:
        from urllib.parse import urlparse

        text = urlparse(text).path
    parts = [part for part in text.split("/") if part]
    if len(parts) < 2 or parts[0] != "g":
        raise AssertionError(path)
    return parts[1]
