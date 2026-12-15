from fastapi.testclient import TestClient


def test_local_html_comments_include_anchors_on_request(hermetic):
    client = TestClient(hermetic.agent_api.app)
    base = "file:///fixtures/reading_%25.html"
    same = [base, base + "#intro", base + "#ref-6"]
    others = [base + "#/post", base + "#!/post", base + "?edition=2#ref-6",
              base.replace("_", "x") + "#ref-6"]
    for url in same + others:
        response = client.post("/captures/save", json={
            "title": "Fixture", "url": url, "platform": "file", "excerpt": "quote", "thought": "note",
        })
        assert response.json()["success"]

    def urls(**params):
        result = client.get("/comments", params={"page_url": base, **params})
        assert result.status_code == 200
        return {row["page_url"] for row in result.json()}

    assert urls(include_anchors=True) == set(same)
    assert urls() == {base}
