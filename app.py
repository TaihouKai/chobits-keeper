"""Main Flask application for TRPG Chatroom"""
from flask import Flask, render_template
from flask_socketio import SocketIO

from trpg.database import init_db, load_room_from_db
from trpg.models import GameRoom
from trpg.socket_handlers import register_socket_handlers, rooms

# Initialize Flask app
app = Flask(__name__)
app.config['SECRET_KEY'] = 'your-secret-key-change-in-production'
socketio = SocketIO(app, cors_allowed_origins="*")

# Initialize database on startup
init_db()

# Register SocketIO handlers
register_socket_handlers(socketio)

@app.route('/')
def landing():
    """Landing page"""
    return render_template('landing.html')

@app.route('/create')
def create():
    """Room creation page"""
    return render_template('index.html')

@app.route('/join')
def join():
    """Join room page"""
    return render_template('join.html')

@app.route('/room/<room_id>')
def room(room_id):
    """Game room page"""
    # Try to load room from database if not in memory
    if room_id not in rooms:
        room_data = load_room_from_db(room_id)
        if room_data:
            room = GameRoom(
                room_id,
                room_data['creator_name'],
                room_data['num_players'],
                room_data['num_ai_players'],
                room_data['background'],
                room_data['rules']
            )
            rooms[room_id] = room
        else:
            return "房间未找到", 404
    return render_template('room.html', room_id=room_id)

if __name__ == '__main__':
    socketio.run(app, debug=True, host='0.0.0.0', port=5000)
