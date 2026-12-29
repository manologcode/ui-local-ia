from flask import Flask, render_template, request, jsonify, Response
import os
import sys
import time
from werkzeug.utils import secure_filename
from ollama import OllamaClient
from update_podcast import create_episode
import requests
import logging
import markdown2
import json
import re

app = Flask(__name__)
logging.basicConfig(level=logging.DEBUG)
# Configuración
UPLOAD_FOLDER = '/app/static/uploads'
AUDIO_FOLDER = '/app/static/audio'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
ALLOWED_AUDIO_EXTENSIONS = {'mp3', 'wav', 'ogg'} # Added allowed audio extensions

# URLs de los servicios
OLLAMA_API_URL = os.environ.get('OLLAMA_API_URL', 'http://localhost:11434')
XTTS_API_URL = os.environ.get('XTTS_API_URL', 'http://192.168.1.69:5008').rstrip('/')
WHISPER_API_URL = os.environ.get('WHISPER_API_URL', 'http://localhost:5090')



PODCAST_TOKEN = os.environ.get('PODCAST_TOKEN', 'your_super_secret_token')
PODCAST_ID = os.environ.get('PODCAST_ID', 1)

# Asegúrate de que existe el directorio para las imágenes subidas
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(AUDIO_FOLDER, exist_ok=True) # Ensure audio directory exists

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
# Set max request size (default 512MB, configurable via environment variable)
max_size_mb = int(os.environ.get('MAX_REQUEST_SIZE_MB', 512))
app.config['MAX_CONTENT_LENGTH'] = max_size_mb * 1024 * 1024

# Inicializar el cliente de Ollama
ollama_client = OllamaClient()

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def allowed_audio_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_AUDIO_EXTENSIONS

def check_service_connection(url, timeout=5):
    """Verifica si un servicio está disponible"""
    try:
        response = requests.get(url, timeout=timeout)
        return 200 <= response.status_code < 400
    except requests.exceptions.RequestException:
        return False

def get_available_services():
    """Obtiene el estado de todos los servicios"""

    return {
        'ollama': check_service_connection(OLLAMA_API_URL),
        'xtts': check_service_connection(XTTS_API_URL),

        'whisper': check_service_connection(WHISPER_API_URL)
    }

@app.route('/')
def index():
    """Página principal con diferentes interacciones"""
    services_status = get_available_services()
    return render_template('index.html', services_status=services_status)

@app.route('/generate-text', methods=['GET', 'POST'])
def generate_text():
    """Endpoint para generar texto"""
    respuesta = None
    modelo_seleccionado = None
    prompt_input = ''
    tiempo_respuesta = None
    available_models = ollama_client.list_models()
    modelos_dict = {model: model for model in available_models} # Create a dictionary for the template

    if request.method == 'POST':
        # Obtener datos del formulario
        prompt_input = request.form.get('prompt', '')
        # Use the first available model as default if none is selected
        modelo_seleccionado = request.form.get('modelo', available_models[0] if available_models else None)

        if modelo_seleccionado:
            # Generar respuesta usando el cliente de Ollama
            inicio = time.time()
            respuesta = ollama_client.generate_response(prompt_input, modelo_seleccionado)
            tiempo_respuesta = round(time.time() - inicio, 2)
            # Formatear respuesta en markdown a HTML
            respuesta = markdown2.markdown(respuesta, extras=['fenced-code-blocks', 'tables', 'task_lists'])
        else:
            respuesta = "Error: No models available from Ollama."

    return render_template('generate_text.html',
                         modelos=modelos_dict,
                         respuesta=respuesta,
                         tiempo_respuesta=tiempo_respuesta,
                         modelo_seleccionado=modelo_seleccionado,
                         prompt_input=prompt_input)

@app.route('/api/generate-stream', methods=['POST'])
def generate_stream():
    """Endpoint para generar texto con streaming en tiempo real"""
    data = request.get_json()
    prompt = data.get('prompt', '')
    modelo = data.get('modelo', '')
    
    if not prompt or not modelo:
        return jsonify({'error': 'Falta prompt o modelo'}), 400
    
    def generate():
        """Generator para SSE (Server-Sent Events)"""
        thinking_text = ""
        response_text = ""
        in_thinking = False
        start_time = time.time()

        def sse(payload):
            return f'data: {json.dumps(payload)}\n\n'
        
        try:
            for kind, chunk in ollama_client.generate_response_stream(prompt, modelo):
                if kind == 'error':
                    yield sse({"type": "error", "content": chunk})
                    return

                if kind == 'thinking':
                    thinking_text += chunk
                    yield sse({"type": "thinking_chunk", "content": chunk})
                    continue

                # kind == 'response': soportar modelos que usan etiquetas <think>
                if '<think>' in chunk:
                    in_thinking = True
                    chunk = chunk.replace('<think>', '')

                if '</think>' in chunk:
                    in_thinking = False
                    chunk = chunk.replace('</think>', '')
                    if thinking_text:
                        yield sse({"type": "thinking", "content": thinking_text})
                        thinking_text = ""
                    if chunk:
                        response_text += chunk
                        yield sse({"type": "response", "content": chunk})
                    continue

                if in_thinking:
                    thinking_text += chunk
                    yield sse({"type": "thinking_chunk", "content": chunk})
                elif chunk:
                    response_text += chunk
                    yield sse({"type": "response", "content": chunk})

            # Enviar evento de finalización con tiempo de respuesta
            elapsed = round(time.time() - start_time, 2)
            yield sse({"type": "done", "elapsed": elapsed})

        except Exception as e:
            yield sse({"type": "error", "content": str(e)})
    
    return Response(generate(), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no'
    })

@app.route('/text-to-audio', methods=['GET', 'POST'])
def text_to_audio():
    """Endpoint para convertir texto a audio"""
    voices = []
    default_voice = 'default'
    try:
        upstream = requests.get(
            f'{XTTS_API_URL}/voices',
            params={'engine': 'chatterbox'},
            timeout=15
        )
        upstream.raise_for_status()
        voices_data = upstream.json()
        voices = voices_data.get('voices') or []
        default_voice = voices_data.get('default_voice') or (
            voices[0] if voices else 'default'
        )
    except requests.exceptions.RequestException as exc:
        app.logger.error("Error loading Chatterbox voices: %s", exc)

    return render_template('text_to_audio.html',
                           api_base_url=request.host_url.rstrip('/'),
                           voices=voices,
                           default_voice=default_voice)


@app.route('/api/tts-voices')
def get_tts_voices():
    """Obtiene las voces de Chatterbox desde el servicio TTS."""
    try:
        upstream = requests.get(
            f'{XTTS_API_URL}/voices',
            params={'engine': 'chatterbox'},
            timeout=15
        )
        upstream.raise_for_status()
        return jsonify(upstream.json()), upstream.status_code
    except requests.exceptions.RequestException as exc:
        app.logger.error("Error loading Chatterbox voices: %s", exc)
        return jsonify({
            'engine': 'chatterbox',
            'default_voice': 'default',
            'voices': ['default']
        }), 502

@app.route('/api/text-to-speech', methods=['POST'])
def create_audio_job():
    """Crea una tarea en el servicio central de texto a voz."""
    data = request.get_json(silent=True) or {}
    text = str(data.get('text', '')).strip()
    if not text:
        return jsonify({'error': 'El texto es obligatorio'}), 400

    payload = {
        'text': text,
        'lang': data.get('lang', 'es'),
        'engine': 'chatterbox',
        'voice': data.get('voice') or 'default'
    }

    try:
        upstream = requests.post(
            f'{XTTS_API_URL}/text-to-speech',
            json=payload,
            timeout=30
        )
        upstream.raise_for_status()
        return jsonify(upstream.json()), upstream.status_code
    except requests.exceptions.RequestException as exc:
        app.logger.error("Error creating audio job: %s", exc)
        detail = _upstream_error(exc)
        return jsonify({'error': detail}), 502


@app.route('/api/audio-status/<job_id>')
def get_audio_job_status(job_id):
    """Consulta el estado de una tarea en el servicio de texto a voz."""
    try:
        upstream = requests.get(
            f'{XTTS_API_URL}/status/{job_id}',
            timeout=15
        )
        upstream.raise_for_status()
        return jsonify(upstream.json()), upstream.status_code
    except requests.exceptions.RequestException as exc:
        app.logger.error("Error checking audio job %s: %s", job_id, exc)
        return jsonify({'error': _upstream_error(exc)}), 502


@app.route('/api/audio/<job_id>')
def download_generated_audio(job_id):
    """Descarga un audio generado sin exponer el servicio interno al navegador."""
    try:
        upstream = requests.get(
            f'{XTTS_API_URL}/audio/{job_id}',
            timeout=(15, 300)
        )
        upstream.raise_for_status()
    except requests.exceptions.RequestException as exc:
        app.logger.error("Error downloading audio job %s: %s", job_id, exc)
        return jsonify({'error': _upstream_error(exc)}), 502

    response = Response(upstream.content, status=upstream.status_code)
    response.headers['Content-Type'] = upstream.headers.get(
        'Content-Type',
        'audio/mpeg'
    )
    response.headers['Content-Disposition'] = (
        f'inline; filename="audio_{job_id}.mp3"'
    )
    return response


def _upstream_error(exc):
    """Obtiene un mensaje útil del servicio TTS sin ocultar el error."""
    response = getattr(exc, 'response', None)
    if response is None:
        return f'No se pudo conectar con el servicio de audio: {exc}'

    try:
        body = response.json()
        if isinstance(body, dict):
            detail = body.get('detail') or body.get('error')
            if detail:
                return detail if isinstance(detail, str) else str(detail)
    except ValueError:
        pass
    return f'El servicio de audio respondió con estado {response.status_code}'

@app.route('/image-to-text', methods=['GET', 'POST'])
def image_to_text():
    """Endpoint para convertir imágenes a texto"""
    respuesta = None
    imagen_subida = None
    error_message = None
    available_models = ollama_client.list_models()
    modelos_dict = {model: model for model in available_models} # Create a dictionary for the template

    if request.method == 'POST':
        # Obtener datos del formulario
        prompt = request.form.get('prompt', '')
        # Use the first available model as default if none is selected
        modelo_seleccionado = request.form.get('modelo', available_models[0] if available_models else None)

        # Obtener la ruta de la imagen subida
        imagen_subida = request.form.get('imagen_subida')

        if imagen_subida and modelo_seleccionado:
            # Construir la ruta completa
            filepath = os.path.join('/app','static', imagen_subida)
            # If we are using a multimodal model, prepare the image
            if os.path.exists(filepath):
                try:
                    respuesta = ollama_client.generate_response(prompt, modelo_seleccionado, filepath)
                except requests.exceptions.ConnectionError:
                    error_message = "Error de conexión: No se pudo conectar al servidor de Ollama. Por favor, verifica que el servidor esté en funcionamiento."
                    print(error_message, file=sys.stderr)
                except requests.exceptions.Timeout:
                    error_message = "Error de tiempo de espera: El servidor tardó demasiado en responder. Por favor, intenta de nuevo."
                    print(error_message, file=sys.stderr)
                except Exception as e:
                    error_message = f"Error inesperado: {str(e)}"
                    print(error_message, file=sys.stderr)
            else:
                error_message = "Error: No se ha encontrado la imagen en la ruta especificada."
                print(error_message, file=sys.stderr)
        elif not imagen_subida:
            error_message = "Error: No se ha subido ninguna imagen."
            print(error_message, file=sys.stderr)
        elif not modelo_seleccionado:
             error_message = "Error: No models available from Ollama."
             print(error_message, file=sys.stderr)


    return render_template('image_to_text.html',
                         modelos=modelos_dict,
                         respuesta=respuesta,
                         imagen_subida=imagen_subida,
                         error_message=error_message)

@app.route('/upload-image', methods=['POST'])
def upload_image():
    """Endpoint para subir imágenes de forma asíncrona"""
    if 'imagen' not in request.files:
        return jsonify({'success': False, 'error': 'No se encontró ninguna imagen'}), 400

    file = request.files['imagen']

    if file.filename == '':
        return jsonify({'success': False, 'error': 'No se seleccionó ninguna imagen'}), 400

    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(filepath)
        imagen_subida = os.path.join('uploads', filename)

        return jsonify({'success': True, 'imagen_subida': imagen_subida}), 200

    return jsonify({'success': False, 'error': 'Tipo de archivo no permitido'}), 400

@app.route('/audio-to-text', methods=['GET', 'POST'])
def audio_to_text():
    """Endpoint for audio to text transcription"""
    transcription = None
    error_message = None
    # Configurable timeout for Whisper service (default 300 seconds = 5 minutes)
    whisper_timeout = int(os.environ.get('WHISPER_TIMEOUT', 300))

    if request.method == 'POST':
        if 'audioFile' not in request.files:
            error_message = "No audio file part in the request."
        else:
            file = request.files['audioFile']
            if file.filename == '':
                error_message = "No selected file."
            else:
                try:
                    # Send the audio file to the Whisper service using requests
                    files = {'audio_file': (file.filename, file.stream, file.content_type)}
                    # Use the hardcoded URL as requested by the user
                    whisper_url = f'{WHISPER_API_URL}/asr?encode=true&task=transcribe&output=txt'
                    response = requests.post(whisper_url, files=files, timeout=whisper_timeout)

                    if response.status_code == 200:
                        # Assuming the response is text directly as per the curl example output=txt
                        transcription = response.text.strip()
                    else:
                        error_message = f"Error from Whisper service: {response.status_code} - {response.text}"
                except requests.exceptions.ConnectionError:
                    error_message = "Connection error: Could not connect to the Whisper service. Please ensure the service is running."
                except requests.exceptions.Timeout:
                    error_message = "Timeout error: The Whisper service took too long to respond. Please try again."
                except Exception as e:
                    error_message = f"An unexpected error occurred: {str(e)}"

    return render_template('audio_to_text.html',
                           transcription=transcription,
                           error_message=error_message)

@app.route('/upload-podcast', methods=['POST'])
def upload_podcast():
    """Endpoint to receive podcast metadata and trigger episode creation"""
    # Get JSON data from the request body
    data = request.get_json()

    if not data:
        return jsonify({'success': False, 'error': 'No JSON data received'}), 400

    text = data.get('text', '')
    title = data.get('title', '')
    mp3_url = data.get('mp3_url', '')

    if not mp3_url:
        return jsonify({'success': False, 'error': 'No mp3_url provided'}), 400

    try:
        response = requests.get(mp3_url, stream=True)
        response.raise_for_status()  # Raise an HTTPError for bad responses (4xx or 5xx)

        # Generate a unique filename
        timestamp = int(time.time())
        audio_filename = f"downloaded_audio_{timestamp}.mp3"
        file_path = os.path.join('/app', 'static', 'audio', audio_filename)

        # Ensure the directory exists
        os.makedirs(os.path.dirname(file_path), exist_ok=True)

        # Save the downloaded file
        with open(file_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

    except requests.exceptions.RequestException as e:
        app.logger.error(f"Error downloading audio file: {e}")
        return jsonify({'success': False, 'error': f'Error downloading audio file: {e}'}), 500

    # Use the local file path for the episode creation
    data={ "token": PODCAST_TOKEN,
           "podcast_id": PODCAST_ID, # Assuming a fixed podcast_id for now
           "title": title,
           "description":text,
           "audio_filepath": file_path}

    # app.logger.info("----------------")
    # app.logger.info(data)

    episode_data = create_episode(**data)
    if episode_data:
        app.logger.info("Episode created successfully:")
        app.logger.info(episode_data)
        # Construct the relative path for the response
        relative_mp3_path = os.path.join('static', 'audio', audio_filename)

        return jsonify({
            'success': True,
            'title': title,
            'mp3_path': relative_mp3_path
        }), 200
    else:
        app.logger.error("Failed to create episode.")
        # Return an error response to the frontend
        return jsonify({
            'success': False,
            'error': 'Failed to create podcast episode. Please try again.'
        }), 500




if __name__ == '__main__':
    # Configurar para que la aplicación sea accesible desde otros contenedores
    app.run(debug=True, host='0.0.0.0')
