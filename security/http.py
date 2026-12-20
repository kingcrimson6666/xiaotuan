"""Product routes for the isolated security candidate."""


class SecurityHTTPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def dispatch_security(service, identity, method, path, body, after, limit, before=None):
    if service is None or identity.device_id is None:
        raise SecurityHTTPError(404, "资源不存在")
    account, device = identity.account, identity.device_id
    if method == "GET" and path == ["status"]:
        return 200, service.device_state(account, device)
    if method == "POST" and path == ["proposals"]:
        if body.get("connector","mock_mail")!="mock_mail":
            return 201, service.propose(account, device, body)
        fields = {"recipient", "subject", "body", "attachments", "purpose", "replace_id", "operation_id", "source_item_id"}
        return 201, service.propose(account, device, {k: v for k, v in body.items() if k in fields})
    if method == "GET" and path == ["approvals"]:
        return 200, service.list_approvals(account, after=after, limit=limit, before=before, device=device)
    if method == "GET" and len(path) == 2 and path[0] == "approvals":
        return 200, service.approval(account, path[1], device=device)
    if method == "POST" and len(path) == 3 and path[0] == "approvals" and path[2] == "decision":
        return 200, service.decide(account, device, path[1], body)
    if method == "POST" and path == ["controls"]:
        return 200, service.controls(account, device, body)
    if method == "GET" and path == ["activity"]:
        return 200, service.activity(account, after=after, limit=limit, before=before, device=device)
    raise SecurityHTTPError(404, "资源不存在")
