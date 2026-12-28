"""Tests for GitHubClient."""
import json
from unittest.mock import MagicMock, patch
import pytest

from ..github_client import GitHubClient, GitHubError


class TestGitHubClientInit:
    """Tests for GitHubClient initialization."""

    def test_init_requires_token(self):
        """Token is required - should raise if not provided."""
        with pytest.raises(ValueError, match="token is required"):
            GitHubClient(token="", owner="test-owner", repo="test-repo")

    def test_init_stores_config(self):
        """Init stores owner, repo, and custom api_url."""
        client = GitHubClient(
            token="test-token",
            owner="my-owner",
            repo="my-repo",
            api_url="https://custom.api.com"
        )
        assert client._token == "test-token"
        assert client._owner == "my-owner"
        assert client._repo == "my-repo"
        assert client._api_url == "https://custom.api.com"

    def test_default_api_url(self):
        """Default API URL is GitHub's API when not provided."""
        client = GitHubClient(token="test-token", owner="owner", repo="repo")
        assert client._api_url == "https://api.github.com"


class TestGitHubClientHeaders:
    """Tests for headers property."""

    def test_headers_contains_auth(self):
        """Headers include Authorization with Bearer token."""
        client = GitHubClient(token="my-token", owner="owner", repo="repo")
        headers = client.headers
        assert "Authorization" in headers
        assert headers["Authorization"] == "Bearer my-token"
        assert headers["Accept"] == "application/vnd.github+json"
        assert headers["X-GitHub-Api-Version"] == "2022-11-28"
        assert headers["Content-Type"] == "application/json"


class TestGitHubClientFetch:
    """Tests for fetch method."""

    def test_fetch_makes_request(self):
        """Fetch makes GET request and returns parsed JSON."""
        client = GitHubClient(token="token", owner="owner", repo="repo")
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps({"key": "value"}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            result = client.fetch("/repos/owner/repo")

            mock_urlopen.assert_called_once()
            call_args = mock_urlopen.call_args[0][0]
            assert call_args.method == "GET"
            assert call_args.full_url == "https://api.github.com/repos/owner/repo"
            assert result == {"key": "value"}

    def test_fetch_raises_on_error(self):
        """Fetch raises GitHubError on HTTP error."""
        client = GitHubClient(token="token", owner="owner", repo="repo")

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.side_effect = Exception("HTTP Error 404: Not Found")

            with pytest.raises(GitHubError, match="404"):
                client.fetch("/repos/owner/repo")

    def test_fetch_handles_204_no_content(self):
        """Fetch returns empty dict on 204 No Content."""
        client = GitHubClient(token="token", owner="owner", repo="repo")
        mock_response = MagicMock()
        mock_response.status = 204

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            result = client.fetch("/repos/owner/repo")
            assert result == {}


class TestGitHubClientDelete:
    """Tests for delete method."""

    def test_delete_makes_delete_request(self):
        """Delete sends DELETE request."""
        client = GitHubClient(token="token", owner="owner", repo="repo")
        mock_response = MagicMock()
        mock_response.status = 204

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            client.delete("/repos/owner/repo/releases/123")

            mock_urlopen.assert_called_once()
            call_args = mock_urlopen.call_args[0][0]
            assert call_args.method == "DELETE"


class TestGitHubClientPaginate:
    """Tests for paginate method."""

    def test_paginate_follows_next_links(self):
        """Paginate follows Link header to fetch all pages."""
        client = GitHubClient(token="token", owner="owner", repo="repo")

        page1 = [{"id": 1}, {"id": 2}]
        page2 = [{"id": 3}, {"id": 4}]

        mock_response1 = MagicMock()
        mock_response1.read.return_value = json.dumps(page1).encode()
        mock_response1.headers = {"Link": '<https://api.github.com/page2>; rel="next"'}

        mock_response2 = MagicMock()
        mock_response2.read.return_value = json.dumps(page2).encode()
        mock_response2.headers = {"Link": ""}

        mock_cm1 = MagicMock()
        mock_cm1.__enter__ = MagicMock(return_value=mock_response1)
        mock_cm1.__exit__ = MagicMock(return_value=False)

        mock_cm2 = MagicMock()
        mock_cm2.__enter__ = MagicMock(return_value=mock_response2)
        mock_cm2.__exit__ = MagicMock(return_value=False)

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.side_effect = [mock_cm1, mock_cm2]

            result = client.paginate("/repos/owner/repo/releases")

            assert result == [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]
            assert mock_urlopen.call_count == 2


class TestGitHubClientConvenience:
    """Tests for convenience methods."""

    def test_get_releases(self):
        """get_releases calls paginate correctly."""
        client = GitHubClient(token="token", owner="owner", repo="repo")

        with patch.object(client, "paginate") as mock_paginate:
            mock_paginate.return_value = [{"id": 1}, {"id": 2}]

            result = client.get_releases()

            mock_paginate.assert_called_once_with("/repos/owner/repo/releases")
            assert result == [{"id": 1}, {"id": 2}]

    def test_get_closed_prs(self):
        """get_closed_prs calls paginate with correct query params."""
        client = GitHubClient(token="token", owner="owner", repo="repo")

        with patch.object(client, "paginate") as mock_paginate:
            mock_paginate.return_value = [{"number": 1}, {"number": 2}]

            result = client.get_closed_prs("main")

            mock_paginate.assert_called_once_with(
                "/repos/owner/repo/pulls?state=closed&base=main"
            )
            assert result == [{"number": 1}, {"number": 2}]

    def test_create_release(self):
        """create_release sends POST request with release data."""
        client = GitHubClient(token="token", owner="owner", repo="repo")
        mock_response = MagicMock()
        mock_response.status = 201
        mock_response.read.return_value = json.dumps({"id": 123}).encode()

        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.return_value.__enter__ = MagicMock(return_value=mock_response)
            mock_urlopen.return_value.__exit__ = MagicMock(return_value=False)

            result = client.create_release(
                tag_name="v1.0.0",
                target_commitish="main",
                name="Release 1.0",
                body="Release notes",
                draft=True,
                prerelease=False
            )

            mock_urlopen.assert_called_once()
            call_args = mock_urlopen.call_args[0][0]
            assert call_args.method == "POST"
            body = json.loads(call_args.data)
            assert body["tag_name"] == "v1.0.0"
            assert body["target_commitish"] == "main"
            assert body["name"] == "Release 1.0"
            assert body["body"] == "Release notes"
            assert body["draft"] is True
            assert body["prerelease"] is False
            assert result == {"id": 123}

    def test_delete_release(self):
        """delete_release calls delete with correct path."""
        client = GitHubClient(token="token", owner="owner", repo="repo")

        with patch.object(client, "delete") as mock_delete:
            client.delete_release(123)

            mock_delete.assert_called_once_with("/repos/owner/repo/releases/123")