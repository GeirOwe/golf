def enter_group(client, path):
    """Open a group that still has no password, using its token."""
    slug = _slug(path)
    application = client.application
    with application.app_context():
        from database import Group, GroupAlias

        group = Group.query.filter_by(slug=slug).one_or_none()
        if group is None:
            alias = GroupAlias.query.filter_by(slug=slug).one_or_none()
            if alias is None:
                raise AssertionError(path)
            group = Group.query.filter_by(id=alias.group_id).one()
        token = group.token
    response = client.get("/g/" + token)
    if response.status_code != 200:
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
