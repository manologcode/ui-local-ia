import os
import requests
import base64
import sys

class OllamaClient:
    def __init__(self, base_api_url=None):
        """
        Inicializa el cliente de Ollama.

        Args:
            base_api_url (str, optional): URL base de la API de Ollama. Si no se proporciona,
                                   se usa la variable de entorno OLLAMA_API_URL o
                                   el valor por defecto 'http://localhost:11434'
        """
        self.base_api_url = base_api_url or os.environ.get('OLLAMA_API_URL', 'http://localhost:11434')
        self.generate_url = f'{self.base_api_url}/api/generate'
        self.tags_url = f'{self.base_api_url}/api/tags'

    def generate_response(self, prompt, modelo, imagen_path=None):

        try:
            payload = self._prepare_payload(prompt, modelo, imagen_path)
            response = requests.post(self.generate_url, json=payload, timeout=60)

            if response.status_code == 200:
                respuesta = response.json()
                return respuesta['response']
            else:
                return f"Error: {response.status_code} - {response.text}"

        except requests.exceptions.Timeout:
            return "Error: La solicitud tardó demasiado tiempo. Por favor, intenta de nuevo."
        except requests.exceptions.ConnectionError as e:
            return f"Error de conexión: No se pudo conectar a Ollama. {str(e)}"
        except requests.exceptions.RequestException as e:
            return f"Error en la solicitud: {str(e)}"
        except Exception as e:
            return f"Error inesperado: {str(e)}"

    def generate_response_stream(self, prompt, modelo, imagen_path=None):
        """
        Genera una respuesta usando streaming.
        Yield tokens conforme se reciben.
        """
        try:
            payload = self._prepare_payload(prompt, modelo, imagen_path)
            payload['stream'] = True
            
            response = requests.post(self.generate_url, json=payload, timeout=None, stream=True)
            
            if response.status_code == 200:
                for line in response.iter_lines():
                    if line:
                        try:
                            import json
                            data = json.loads(line)
                            if 'response' in data:
                                yield data['response']
                        except:
                            pass
            else:
                yield f"Error: {response.status_code}"
        except Exception as e:
            yield f"Error: {str(e)}"

    def _prepare_payload(self, prompt, modelo, imagen_path=None, stream=False):
        payload = {
            'model': modelo,
            'prompt': prompt,
            'stream': stream,
            'options': {
                'num_ctx': 1024,
                'num_batch': 32
            }
        }

        if imagen_path and os.path.exists(imagen_path):
            with open( imagen_path, 'rb') as img_file:
                img_base64 = base64.b64encode(img_file.read()).decode('utf-8')
                payload['images'] = [img_base64]

        return payload

    def list_models(self):

        try:
            response = requests.get(self.tags_url, timeout=60)
            response.raise_for_status()  # Raise an exception for bad status codes

            data = response.json()
            models = [model['name'] for model in data.get('models', [])]
            return models

        except requests.exceptions.RequestException as e:
            print(f"Error fetching models: {e}", file=sys.stderr)
            return []
