"""Create the first administrator through the MultiAgent API's loopback-only setup."""
from getpass import getpass
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import os
import sys


def request(path, body=None, headers=None):
    conn = HTTPConnection("127.0.0.1", 8000, timeout=30)
    try:
        conn.request("GET" if body is None else "POST", "/api/v1/auth/" + path,
                     body=None if body is None else json.dumps(body).encode(),
                     headers={"Content-Type": "application/json", "X-Forwarded-Proto": "https",
                              **(headers or {})})
        response = conn.getresponse()
        payload = json.loads(response.read())
        if response.status >= 400:
            code = payload.get("error", {}).get("code", "UNKNOWN")
            raise SystemExit(f"请求失败 HTTP {response.status} ({code})")
        cookies = SimpleCookie()
        for key, value in response.getheaders():
            if key.lower() == "set-cookie":
                cookies.load(value)
        return payload, cookies
    finally:
        conn.close()


def main():
    status, _ = request("status")
    if status.get("development_http") is not False:
        raise SystemExit("请检查服务的生产 HTTPS 配置。")
    if status.get("initialized") is True:
        print("多智能体实例已有管理员。")
        return
    if not sys.stdin.isatty():
        raise SystemExit("请在交互终端执行 docker compose exec，密码将在隐藏提示中输入。")
    name = input("新多智能体管理员账号（小写英文字母开头，3 至 64 位）：").strip()
    password = getpass("新密码：")
    if password != getpass("再输入一次："):
        raise SystemExit("两次密码不一致。")
    csrf, cookies = request("csrf")
    preauth = cookies.get("zhangpu_multiagent_preauth")
    if not preauth or not preauth["secure"]:
        raise SystemExit("未收到生产实例的预登录 Cookie。")
    origin = os.environ["FINANCE_ALLOWED_WEB_ORIGINS"].split(",")[0].strip()
    if not origin.startswith("https://"):
        raise SystemExit("生产站点必须配置 HTTPS Origin。")
    result, auth = request("setup", {"username": name, "password": password},
                           {"Origin": origin, "Cookie": preauth.OutputString(attrs=[]),
                            "X-CSRF-Token": csrf["csrf_token"]})
    if result.get("user", {}).get("role") != "super_admin":
        raise SystemExit("请核对实例初始化状态。")
    cookie = auth["zhangpu_multiagent_session"]
    request("logout", {}, {"Origin": origin, "Cookie": cookie.OutputString(attrs=[]),
                           "X-CSRF-Token": result["csrf_token"]})
    print("多智能体管理员已创建，可使用该账号登录新站点。")


if __name__ == "__main__":
    main()
