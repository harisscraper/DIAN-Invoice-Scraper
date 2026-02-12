from flask import Flask, request, render_template, send_file, jsonify, session
from flask_socketio import SocketIO, emit
import pandas as pd
import os
import uuid
from werkzeug.utils import secure_filename
from datetime import datetime
import threading
from scraper import DianScraper

app = Flask(__name__)
app.config['SECRET_KEY'] = 'your-secret-key-here'
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50MB max
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['RESULT_FOLDER'] = 'results'
app.config['DOWNLOAD_FOLDER'] = 'downloads'

# Create folders
for folder in ['uploads', 'results', 'downloads']:
    os.makedirs(folder, exist_ok=True)

socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Store active scrapers
active_scrapers = {}
processing_status = {}

ALLOWED_EXTENSIONS = {'xlsx', 'xls', 'csv'}

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/upload', methods=['POST'])
def upload_file():
    """Upload and preview Excel file"""
    try:
        if 'file' not in request.files:
            return jsonify({'error': 'No file uploaded'}), 400
        
        file = request.files['file']
        
        if file.filename == '':
            return jsonify({'error': 'No file selected'}), 400
        
        if not allowed_file(file.filename):
            return jsonify({'error': 'Invalid file type. Please upload Excel or CSV file'}), 400
        
        # Generate unique session ID
        session_id = str(uuid.uuid4())
        
        # Save file
        filename = secure_filename(file.filename)
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], f"{session_id}_{filename}")
        file.save(filepath)
        
        # Read file
        if filename.endswith('.csv'):
            df = pd.read_csv(filepath)
        else:
            df = pd.read_excel(filepath)
        
        # Get IDs from first column
        ids = df.iloc[:, 0].dropna().astype(str).tolist()
        
        # Preview first 10 rows
        preview_df = df.head(10)
        preview_html = preview_df.to_html(classes='table table-striped table-sm', index=False)
        
        return jsonify({
            'success': True,
            'session_id': session_id,
            'filename': filename,
            'filepath': filepath,
            'total_ids': len(ids),
            'columns': list(df.columns),
            'preview': preview_html,
            'ids_preview': ids[:10]
        })
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/start_processing', methods=['POST'])
def start_processing():
    """Start the scraping process"""
    try:
        data = request.json
        session_id = data.get('session_id')
        filepath = data.get('filepath')
        
        if not session_id or not filepath:
            return jsonify({'error': 'Missing session_id or filepath'}), 400
        
        if not os.path.exists(filepath):
            return jsonify({'error': 'File not found'}), 400
        
        # Check if already processing
        if session_id in active_scrapers and active_scrapers[session_id].is_running:
            return jsonify({'error': 'Already processing'}), 400
        
        # Read IDs
        if filepath.endswith('.csv'):
            df = pd.read_csv(filepath)
        else:
            df = pd.read_excel(filepath)
        
        ids = df.iloc[:, 0].dropna().astype(str).tolist()
        
        # Setup result file
        result_filename = f"results_{session_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        result_filepath = os.path.join(app.config['RESULT_FOLDER'], result_filename)
        
        # Download directory for this session
        download_dir = os.path.join(app.config['DOWNLOAD_FOLDER'], session_id)
        
        # Status callback function
        def status_callback(status):
            processing_status[session_id] = status
            socketio.emit('status_update', {
                'session_id': session_id,
                **status
            })
        
        # Create scraper
        scraper = DianScraper(
            download_dir=download_dir,
            result_file=result_filepath,
            status_callback=status_callback
        )
        
        active_scrapers[session_id] = scraper
        
        # Start processing in background thread
        def run_scraper():
            try:
                result = scraper.process_all(ids)
                socketio.emit('processing_complete', {
                    'session_id': session_id,
                    **result
                })
            except Exception as e:
                socketio.emit('processing_error', {
                    'session_id': session_id,
                    'error': str(e)
                })
        
        thread = threading.Thread(target=run_scraper)
        thread.daemon = True
        thread.start()
        
        return jsonify({
            'success': True,
            'session_id': session_id,
            'message': 'Processing started',
            'total_ids': len(ids)
        })
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/stop_processing', methods=['POST'])
def stop_processing():
    """Stop the scraping process"""
    try:
        data = request.json
        session_id = data.get('session_id')
        
        if session_id in active_scrapers:
            active_scrapers[session_id].stop()
            return jsonify({'success': True, 'message': 'Stop requested'})
        
        return jsonify({'error': 'Session not found'}), 404
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/status/<session_id>')
def get_status(session_id):
    """Get current processing status"""
    if session_id in processing_status:
        return jsonify(processing_status[session_id])
    return jsonify({'status': 'unknown'})

@app.route('/download/<session_id>')
def download_result(session_id):
    """Download result file"""
    try:
        # Find result file for session
        result_files = [f for f in os.listdir(app.config['RESULT_FOLDER']) 
                       if f.startswith(f"results_{session_id}")]
        
        if not result_files:
            return jsonify({'error': 'Result file not found'}), 404
        
        # Get most recent
        result_file = sorted(result_files)[-1]
        filepath = os.path.join(app.config['RESULT_FOLDER'], result_file)
        
        return send_file(
            filepath,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=result_file
        )
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@socketio.on('connect')
def handle_connect():
    print('Client connected')

@socketio.on('disconnect')
def handle_disconnect():
    print('Client disconnected')

if __name__ == '__main__':
    socketio.run(app, debug=True, port=5000, allow_unsafe_werkzeug=True)