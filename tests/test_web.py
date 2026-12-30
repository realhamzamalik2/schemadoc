import time

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from schemadoc.web import app  # noqa: E402


def test_demo_run_in_the_browser_interface():
    client = TestClient(app)
    assert "Check schema" in client.get("/").text
    job = client.post("/start", data={"mode": "demo"}, follow_redirects=False).headers["location"]
    for _ in range(200):
        state = client.get(job + "/status").json()
        if state["ready"] or state["error"]:
            break
        time.sleep(0.1)
    assert state["ready"], state
    assert "Schema map of" in client.get(job).text
    assert client.get(job + "/export.json").json()["urls_found"] == 316
    assert client.get(job + "/export.csv").status_code == 200
    assert "New check" in client.get(job).text
    assert "New check" not in client.get(job + "/export.html").text


def test_bad_address():
    assert TestClient(app).post("/start", data={"url": "file:///etc/passwd"}).status_code == 400
