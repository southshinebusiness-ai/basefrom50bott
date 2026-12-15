"""Verify HTTPS, including the two non-paying callback paths. No real orders."""
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def check_routes(host):
    for path, data, status, expected in (
        ("/health", None, 200, b"ok"),
        ("/yoomoney/notify", b"", 200, b"test ok"),
        ("/yoomoney/notify", b"notification_type=p2p-incoming&label=smoke-test-invalid&sign=invalid",
         403, b"invalid signature"),
    ):
        for attempt in range(3):
            try:
                url = "https://" + host + path
                try:
                    response = urlopen(url, data=data, timeout=6)
                except HTTPError as exc:
                    response = exc
                with response:
                    if (response.geturl() == url and response.status == status
                            and response.read(64).strip() == expected):
                        break
            except (URLError, TimeoutError, OSError):
                pass
            if attempt == 2:
                raise RuntimeError("HTTPS callback or health check failed")
            time.sleep(2)
    print("HTTPS health 200, empty test 200, bad signature 403", flush=True)


if __name__ == "__main__":
    check_routes("5.129.247.209")
