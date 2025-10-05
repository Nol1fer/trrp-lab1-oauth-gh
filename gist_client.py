import requests
import http.server
import socketserver
import threading
import webbrowser
import keyring
from urllib.parse import urlencode, parse_qs, urlparse
from dotenv import dotenv_values


class GitHubGistClient:
    def __init__(self, client_id, client_secret):
        self.client_id = client_id
        self.client_secret = client_secret
        self.base_url = "https://api.github.com"
        self.access_token = None
        self.authorization_code = None
        self.callback_received = threading.Event()
        self.load_token_keyring()

    def start_local_server(self, port=8000):

        class CallbackHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)

            def do_GET(self):
                parsed_path = urlparse(self.path)
                if parsed_path.path == "/callback":
                    query_params = parse_qs(parsed_path.query)

                    # Получаем код авторизации
                    if "code" in query_params:
                        code = query_params["code"][0]
                        self.server.client.authorization_code = code
                        self.server.client.callback_received.set()

                    # Отправляем успешный ответ
                    self.send_response(200)
                    self.send_header("Content-type", "text/html")
                    self.end_headers()
                    self.wfile.write(
                        b"""
                    <html>
                        <body>
                            <h2>Authentication Successful!</h2>
                            <p>You can close this window and return to the application.</p>
                            <script>window.close();</script>
                        </body>
                    </html>
                    """
                    )
                else:
                    self.send_error(404, "File not found")

        class CallbackServer(socketserver.TCPServer):
            def __init__(self, server_address, handler_class, client):
                super().__init__(server_address, handler_class)
                self.client = client

            allow_reuse_address = True

        server = CallbackServer(("localhost", port), CallbackHandler, self)

        print(f"Starting local server on http://localhost:{port}")
        print("Waiting for GitHub callback...")

        # Обработать 1 запрос и выключиться
        def handle_one_request():
            server.handle_request()

        server_thread = threading.Thread(target=handle_one_request)
        server_thread.daemon = True
        server_thread.start()

        return server

    def authenticate(self):
        # Проверить есть ли сохраненный валидный токен
        if self.access_token and self.validate_token():
            print("Using existing access token")
            return True

        # Запуск локального серверка
        self.start_local_server()

        # Шаг 1: Генерируем ссылку для авторизации
        auth_url = self.get_authorization_url()

        # Шаг 2: Открываем браузер для аутентификации пользователя
        print(f"Opening browser for authentication...")
        chrome_path = (
            "C:/Program Files/Google/Chrome/Application/chrome.exe %s --incognito"
        )
        webbrowser.get(chrome_path).open(auth_url)

        # Шаг 3: Ждем колбэк с кодом авторизации 60 секунд
        self.callback_received.wait(timeout=60)

        if self.authorization_code:
            print("Authorization code received!")

            # Шаг 4: Меняем код на токен
            token = self.exchange_code_for_token(self.authorization_code)
            if token:
                print("Successfully authenticated with GitHub!")
                return True
            else:
                print("Failed to exchange code for token")
                return False
        else:
            print("No authorization code received within timeout")
            return False

    def get_authorization_url(self):
        params = {
            "client_id": self.client_id,
            "redirect_uri": "http://localhost:8000/callback",
            "scope": "gist",
            "response_type": "code",
            "state": "random_state_string",
        }
        return f"https://github.com/login/oauth/authorize?{urlencode(params)}"

    def exchange_code_for_token(self, authorization_code):
        token_url = "https://github.com/login/oauth/access_token"
        data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": authorization_code,
            "redirect_uri": "http://localhost:8000/callback",
        }
        headers = {"Accept": "application/json"}

        try:
            response = requests.post(token_url, data=data, headers=headers)
            response.raise_for_status()
            token_data = response.json()
            self.access_token = token_data.get("access_token")

            if self.access_token:
                self.save_token_keyring()

            return self.access_token
        except requests.exceptions.RequestException as e:
            print(f"Error exchanging code for token: {e}")
            return None

    def make_authenticated_request(self, method, endpoint, data=None, retry=True):
        if not self.access_token:
            raise Exception("No access token available")

        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/vnd.github.v3+json",
        }

        if method.upper() == "GET":
            response = requests.get(url, headers=headers)
        elif method.upper() == "POST":
            response = requests.post(url, headers=headers, json=data)
        elif method.upper() == "PATCH":
            response = requests.patch(url, headers=headers, json=data)
        elif method.upper() == "DELETE":
            response = requests.delete(url, headers=headers)

        # Если не авторизованы и еще не попытались снова, то пытаемся снова аутентифицировать пользователя
        if response.status_code == 401 and retry:
            print("Token expired, attempting re-authentication...")
            if self.authenticate():  # Получить новый токен
                return self.make_authenticated_request(
                    method, endpoint, data, retry=False
                )

        return response

    def create_gist(self, description, files, public=True):
        data = {"description": description, "public": public, "files": files}
        response = self.make_authenticated_request("POST", "/gists", data)
        return response.json() if response.status_code == 201 else None

    def list_gists(self):
        response = self.make_authenticated_request("GET", "/gists")
        return response.json() if response.status_code == 200 else None

    def get_gist(self, gist_id):
        response = self.make_authenticated_request("GET", f"/gists/{gist_id}")
        return response.json() if response.status_code == 200 else None

    def update_gist(self, gist_id, description=None, files=None):
        data = {}
        if description:
            data["description"] = description
        if files:
            data["files"] = files

        response = self.make_authenticated_request("PATCH", f"/gists/{gist_id}", data)
        return response.json() if response.status_code == 200 else None

    def delete_gist(self, gist_id):
        response = self.make_authenticated_request("DELETE", f"/gists/{gist_id}")
        return response.status_code == 204

    def save_token_keyring(self):
        if self.access_token:
            try:
                # Сохранить в Windows Credential Manager
                keyring.set_password(
                    "github_gist_app",
                    "access_token",
                    self.access_token,
                )
                print("Token saved to Windows Credential Manager")
            except Exception as e:
                print(f"Warning: Could not save token to keyring: {e}")

    def load_token_keyring(self):
        try:
            token = keyring.get_password("github_gist_app", "access_token")
            if token:
                self.access_token = token
                print("Loaded existing access token (Windows Credential Manager)")
                return True
        except Exception as e:
            print(f"Warning: Could not load token from keyring: {e}")
        return False

    def clear_token_keyring(self):
        try:
            keyring.delete_password("github_gist_app", "access_token")
            print("Token cleared from Windows Credential Manager")
        except Exception as e:
            print(f"Warning: Could not clear token from keyring: {e}")

    def validate_token(self):
        if not self.access_token:
            return False

        try:
            # Делаем простой АПИ запрос для проверки токена
            response = self.make_authenticated_request("GET", "/user")
            if response.status_code == 200:
                return True
            else:
                print("Token validation failed, re-authentication required")
                self.clear_token_keyring()
                return False
        except Exception as e:
            print(f"Token validation error: {e}")
            self.clear_token_keyring()
            return False


def main():
    config = dotenv_values(".env")
    client = GitHubGistClient(
        client_id=config["TEST_GITHUB_CLIENT_ID"],
        client_secret=config["TEST_GITHUB_CLIENT_SECRET"],
    )

    # Аутентификация
    if client.authenticate():
        print("Authentication successful!")

        while True:
            print("\n=== GitHub Gist Manager ===")
            print("1. List my gists")
            print("2. Create new gist")
            print("3. Get gist details")
            print("4. Update gist description")
            print("5. Delete gist")
            print("6. Logout and clear token")
            print("7. Exit")

            choice = input("Choose an option: ")

            if choice == "1":
                gists = client.list_gists()
                if gists:
                    for gist in gists:
                        print(
                            f"- {gist['description'] or 'No description'}: {gist['html_url']}"
                        )
                else:
                    print("No gists found or error fetching gists")

            elif choice == "2":
                description = input("Enter gist description: ")
                filename = input("Enter filename: ")
                content = input("Enter file content: ")

                files = {filename: {"content": content}}
                new_gist = client.create_gist(description, files)
                if new_gist:
                    print(f"Gist created: {new_gist['html_url']}")
                else:
                    print("Failed to create gist")

            elif choice == "3":
                gist_id = input("Enter gist ID: ")
                gist = client.get_gist(gist_id)
                if gist:
                    print(f"Description: {gist['description']}")
                    print(f"URL: {gist['html_url']}")
                    for filename in gist["files"].items():
                        print(f"File: {filename}")
                else:
                    print("Gist not found")

            elif choice == "4":
                gist_id = input("Enter gist ID to update: ")
                description = input(
                    "Enter new description (press enter to keep current): "
                )
                description = description if description else None

                updated = client.update_gist(gist_id, description=description)
                if updated:
                    print("Gist updated successfully")
                else:
                    print("Failed to update gist")

            elif choice == "5":
                gist_id = input("Enter gist ID to delete: ")
                if client.delete_gist(gist_id):
                    print("Gist deleted successfully")
                else:
                    print("Failed to delete gist")

            elif choice == "6":
                client.clear_token_keyring()
                print("Logged out and token cleared. Restart app to re-authenticate.")
                break

            elif choice == "7":
                print("Goodbye!")
                break

            else:
                print("Invalid option")

    else:
        print("Authentication failed!")


if __name__ == "__main__":
    main()
