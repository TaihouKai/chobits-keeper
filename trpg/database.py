"""Database operations for TRPG Chatroom"""
import sqlite3
import json
from datetime import datetime
from pathlib import Path
from trpg.config import DB_NAME

# Database file is in project root
def get_db_path():
    """Get database file path in project root"""
    project_root = Path(__file__).parent.parent
    return project_root / DB_NAME

def init_db():
    """Initialize SQLite database with tables for rooms and messages"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    
    # Rooms table
    c.execute('''CREATE TABLE IF NOT EXISTS rooms
                 (room_id TEXT PRIMARY KEY,
                  creator_name TEXT,
                  num_players INTEGER,
                  num_ai_players INTEGER,
                  background TEXT,
                  rules TEXT,
                  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    
    # Messages table
    c.execute('''CREATE TABLE IF NOT EXISTS messages
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  room_id TEXT,
                  message_type TEXT,
                  sender TEXT,
                  message TEXT,
                  timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  FOREIGN KEY (room_id) REFERENCES rooms(room_id))''')
    
    # Player characters table
    c.execute('''CREATE TABLE IF NOT EXISTS player_characters
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  room_id TEXT,
                  player_name TEXT,
                  character_background TEXT,
                  character_attributes TEXT,
                  filtered_attributes TEXT,
                  timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  FOREIGN KEY (room_id) REFERENCES rooms(room_id),
                  UNIQUE(room_id, player_name))''')
    
    # Create index for faster queries
    c.execute('''CREATE INDEX IF NOT EXISTS idx_messages_room_id 
                 ON messages(room_id, timestamp)''')
    
    # Secret info table for game keeper
    c.execute('''CREATE TABLE IF NOT EXISTS secret_info
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  room_id TEXT,
                  info_key TEXT,
                  info_value TEXT,
                  timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  FOREIGN KEY (room_id) REFERENCES rooms(room_id),
                  UNIQUE(room_id, info_key))''')
    
    conn.commit()
    conn.close()

def save_message_to_db(room_id, message_type, sender, message):
    """Save message to SQLite database"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''INSERT INTO messages (room_id, message_type, sender, message, timestamp)
                 VALUES (?, ?, ?, ?, ?)''',
              (room_id, message_type, sender, message, datetime.now().isoformat()))
    conn.commit()
    conn.close()

def get_messages_from_db(room_id):
    """Get all messages for a room from database"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''SELECT message_type, sender, message, timestamp
                 FROM messages
                 WHERE room_id = ?
                 ORDER BY timestamp ASC''', (room_id,))
    messages = []
    for row in c.fetchall():
        messages.append({
            'type': row[0],
            'sender': row[1],
            'message': row[2],
            'timestamp': row[3]
        })
    conn.close()
    return messages

def save_room_to_db(room_id, creator_name, num_players, num_ai_players, background, rules):
    """Save room to SQLite database"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''INSERT OR REPLACE INTO rooms 
                 (room_id, creator_name, num_players, num_ai_players, background, rules)
                 VALUES (?, ?, ?, ?, ?, ?)''',
              (room_id, creator_name, num_players, num_ai_players, background, rules))
    conn.commit()
    conn.close()

def load_room_from_db(room_id):
    """Load room from database"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''SELECT creator_name, num_players, num_ai_players, background, rules
                 FROM rooms WHERE room_id = ?''', (room_id,))
    row = c.fetchone()
    conn.close()
    if row:
        return {
            'creator_name': row[0],
            'num_players': row[1],
            'num_ai_players': row[2],
            'background': row[3],
            'rules': row[4]
        }
    return None

def save_secret_info(room_id, info_key, info_value):
    """Save secret info for game keeper"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''INSERT OR REPLACE INTO secret_info (room_id, info_key, info_value, timestamp)
                 VALUES (?, ?, ?, ?)''',
              (room_id, info_key, info_value, datetime.now().isoformat()))
    conn.commit()
    conn.close()

def get_secret_info(room_id):
    """Get all secret info for a room"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''SELECT info_key, info_value FROM secret_info WHERE room_id = ?''', (room_id,))
    secret_info = {}
    for row in c.fetchall():
        secret_info[row[0]] = row[1]
    conn.close()
    return secret_info

def save_player_character(room_id, player_name, character_background, character_attributes=None):
    """Save player character information"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''INSERT OR REPLACE INTO player_characters 
                 (room_id, player_name, character_background, character_attributes, timestamp)
                 VALUES (?, ?, ?, ?, ?)''',
              (room_id, player_name, character_background, 
               json.dumps(character_attributes) if character_attributes else None,
               datetime.now().isoformat()))
    conn.commit()
    conn.close()

def get_player_character(room_id, player_name):
    """Get player character information"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''SELECT character_background, character_attributes, filtered_attributes
                 FROM player_characters WHERE room_id = ? AND player_name = ?''', 
              (room_id, player_name))
    row = c.fetchone()
    conn.close()
    if row:
        return {
            'character_background': row[0],
            'character_attributes': json.loads(row[1]) if row[1] else None,
            'filtered_attributes': json.loads(row[2]) if row[2] else None
        }
    return None

def update_filtered_attributes(room_id, player_name, filtered_attributes):
    """Update filtered attributes after game keeper analysis"""
    conn = sqlite3.connect(str(get_db_path()))
    c = conn.cursor()
    c.execute('''UPDATE player_characters 
                 SET filtered_attributes = ?
                 WHERE room_id = ? AND player_name = ?''',
              (json.dumps(filtered_attributes), room_id, player_name))
    conn.commit()
    conn.close()
