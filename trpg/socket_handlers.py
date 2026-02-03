"""SocketIO event handlers for TRPG Chatroom"""
import uuid
from datetime import datetime
from flask_socketio import emit, join_room, leave_room
from flask import request

from trpg.models import GameRoom
from trpg.database import (
    save_room_to_db, load_room_from_db, save_message_to_db, 
    get_messages_from_db, get_player_character
)
from trpg.ai_handlers import (
    initialize_ai_players, trigger_ai_players_response, 
    get_game_keeper_response, analyze_player_character
)
from trpg.database import (
    save_player_character, get_player_character
)
from trpg.config import (
    GAME_KEEPER_NAME, GAME_KEEPER_CHINESE_NAME,
    get_game_keeper_display_name, get_question_keywords
)

# Store game rooms (in-memory for active sessions)
rooms = {}

def get_or_load_room(room_id):
    """Get room from memory or load from database"""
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
            return room
        return None
    return rooms[room_id]

def register_socket_handlers(socketio):
    """Register all SocketIO event handlers"""
    
    @socketio.on('create_room')
    def handle_create_room(data):
        room_id = str(uuid.uuid4())[:8]
        # Game keeper name is fixed as 'game_keeper' for internal storage
        game_keeper_display = get_game_keeper_display_name()
        
        num_players = int(data.get('num_players', 4))
        num_ai_players = int(data.get('num_ai_players', 0))
        background = data.get('background', '')
        rules = data.get('rules', '')
        player_name = data.get('player_name', '玩家')
        character_background = data.get('character_background', '')
        
        # Use fixed 'game_keeper' as creator_name for database compatibility
        room = GameRoom(room_id, GAME_KEEPER_NAME, num_players, num_ai_players, background, rules)
        rooms[room_id] = room
        
        # Save room to database
        save_room_to_db(room_id, GAME_KEEPER_NAME, num_players, num_ai_players, background, rules)
        
        # Creator joins as first player (don't emit join message, will be handled by client)
        join_room(room_id)
        room.add_player(request.sid, player_name, 'human')
        # Note: Don't emit join message here to avoid duplicate "joined" messages
        
        # Save creator's character information
        if character_background:
            save_player_character(room_id, player_name, character_background)
            # Analyze character and filter attributes
            analyze_player_character(room, player_name, character_background, socketio)
        
        # Send welcome message from AI game keeper
        welcome_msg = {
            'type': 'game_keeper',
            'sender': game_keeper_display,
            'message': f'欢迎来到 TRPG 会话！房间 ID：{room_id}。我是您的 AI 游戏主持人 {game_keeper_display}。让我们开始冒险吧！',
            'timestamp': datetime.now().isoformat()
        }
        save_message_to_db(room_id, 'game_keeper', game_keeper_display, welcome_msg['message'])
        
        emit('room_created', {'room_id': room_id})
        socketio.emit('message', welcome_msg, room=room_id)
        
        # Initialize AI players if needed
        if room.num_ai_players > 0:
            initialize_ai_players(room, socketio)
            # Trigger AI players to take initial action after welcome message
            from trpg.ai_handlers import trigger_ai_players_proactive_action
            trigger_ai_players_proactive_action(room, socketio)
    
    @socketio.on('join_room')
    def handle_join_room(data):
        room_id = data.get('room_id')
        player_name = data.get('player_name', 'Player')
        
        room = get_or_load_room(room_id)
        if not room:
            emit('error', {'message': '房间未找到'})
            return
        
        join_room(room_id)
        
        # Check if player is already in room (to avoid duplicate join messages)
        is_new_join = request.sid not in room.players
        
        # Check if room is full (only for new joins, not reconnections)
        if is_new_join and room.is_full():
            emit('error', {'message': '房间已满'})
            return
        
        # Add player (only if not already in room)
        if is_new_join:
            room.add_player(request.sid, player_name, 'human')
        
        # Save player character information
        character_background = data.get('character_background', '')
        if character_background:
            save_player_character(room_id, player_name, character_background)
            # Analyze character and filter attributes
            analyze_player_character(room, player_name, character_background, socketio)
        
        # Load messages from database
        messages = get_messages_from_db(room_id)
        
        # Get player character information for all players
        players_with_info = []
        for player in room.get_all_participants():
            player_info = {'name': player['name'], 'type': player['type']}
            if player['type'] != 'game_keeper':
                char_data = get_player_character(room_id, player['name'])
                if char_data:
                    player_info['character_background'] = char_data.get('character_background', '')
                    player_info['filtered_attributes'] = char_data.get('filtered_attributes', {}) or {}
                else:
                    player_info['character_background'] = ''
                    player_info['filtered_attributes'] = {}
            players_with_info.append(player_info)
        
        # Send room info
        emit('room_info', {
            'background': room.background,
            'rules': room.rules,
            'players': players_with_info,
            'messages': messages
        })
        
        # Only notify others if this is a new join (not a reconnection)
        if is_new_join:
            join_msg = {
                'type': 'system',
                'message': f'{player_name} 加入了游戏',
                'timestamp': datetime.now().isoformat()
            }
            save_message_to_db(room_id, 'system', '系统', join_msg['message'])
            socketio.emit('message', join_msg, room=room_id)
        
        # Initialize AI players if needed
        if len(room.players) == 1 and room.num_ai_players > 0:
            initialize_ai_players(room, socketio)
    
    @socketio.on('send_message')
    def handle_message(data):
        room_id = data.get('room_id')
        message = data.get('message', '')
        player_name = data.get('player_name', 'Player')
        
        room = get_or_load_room(room_id)
        if not room:
            emit('error', {'message': '房间未找到'})
            return
        
        player = room.players.get(request.sid)
        if not player:
            emit('error', {'message': '您不在此房间中'})
            return
        
        # Add player message
        msg = {
            'type': 'player',
            'sender': player_name,
            'message': message,
            'timestamp': datetime.now().isoformat()
        }
        
        # Save to database
        save_message_to_db(room_id, 'player', player_name, message)
        socketio.emit('message', msg, room=room_id)
        
        # Check if this is a dice roll result or question to game keeper
        is_dice_roll = '投掷了' in message or '骰子' in message or 'dice' in message.lower()
        question_keywords = get_question_keywords()
        has_gk_keyword = any(word in message for word in question_keywords)
        is_question = has_gk_keyword  # If mentions game keeper, treat as question to game keeper
        
        if is_dice_roll or is_question:
            # Dice roll results or questions should go directly to game keeper
            get_game_keeper_response(room, message, player_name, socketio)
        else:
            # Regular message, trigger AI players to respond
            trigger_ai_players_response(room, message, player_name, socketio)
        
        # Note: Game keeper response for turn actions is triggered by commit action
    
    @socketio.on('commit_turn')
    def handle_commit_turn(data):
        room_id = data.get('room_id')
        player_name = data.get('player_name', 'Player')
        
        room = get_or_load_room(room_id)
        if not room:
            emit('error', {'message': '房间未找到'})
            return
        
        # Check if all players have already committed (waiting for game keeper)
        if room.all_players_committed():
            emit('error', {'message': '所有玩家已提交回合，请等待游戏主持人响应'})
            return
        
        # Prevent double commit
        if player_name in room.committing_players or player_name in room.committed_players_this_turn:
            emit('error', {'message': '您已经提交过此回合'})
            return
        
        room.committing_players.add(player_name)
        
        try:
            # Get all messages from database
            db_messages = get_messages_from_db(room_id)
            
            # Get all player messages since last game keeper message
            # This represents the player's final decision/actions for this turn
            last_gk_index = -1
            for i in range(len(db_messages) - 1, -1, -1):
                if db_messages[i]['type'] == 'game_keeper':
                    last_gk_index = i
                    break
            
            # Collect all player messages since last game keeper message
            player_turn_summary = []
            for i in range(last_gk_index + 1, len(db_messages)):
                if db_messages[i]['type'] == 'player':
                    player_turn_summary.append(f"{db_messages[i]['sender']}: {db_messages[i]['message']}")
            
            # Combine all player actions into a summary
            # If no player messages, use empty string - game keeper will interpret this
            turn_input = "\n".join(player_turn_summary) if player_turn_summary else ""
            
            # Mark player as committed
            room.committed_players_this_turn.add(player_name)
            
            # Always send commit notification message
            commit_msg = {
                'type': 'system',
                'message': f'{player_name} 提交了回合 ({len(room.committed_players_this_turn)}/{len(room.get_all_player_names())})',
                'timestamp': datetime.now().isoformat()
            }
            save_message_to_db(room_id, 'system', '系统', commit_msg['message'])
            socketio.emit('message', commit_msg, room=room_id)
            
            # Check if all players have committed
            all_committed = room.all_players_committed()
            
            if room.game_keeper_active and all_committed:
                # All players have committed, send to game keeper
                get_game_keeper_response(room, turn_input, player_name, socketio)
            else:
                # Not all players committed yet, just update status
                socketio.emit('turn_status_update', {
                    'committed_players': list(room.committed_players_this_turn),
                    'total_players': len(room.get_all_player_names()),
                    'all_committed': False
                }, room=room_id)
        finally:
            # Remove from committing set after a delay
            import threading
            def remove_commit_lock():
                import time
                time.sleep(2)
                room.committing_players.discard(player_name)
            threading.Thread(target=remove_commit_lock, daemon=True).start()
    
    @socketio.on('disconnect')
    def handle_disconnect():
        # Remove player from rooms
        # Only emit leave message if player was actually in a room and had been playing
        for room_id, room in rooms.items():
            if request.sid in room.players:
                player = room.players[request.sid]
                player_name = player['name']
                
                # Check if there are any messages from this player (to avoid false positives on initial connection)
                db_messages = get_messages_from_db(room_id)
                has_player_messages = any(msg['type'] == 'player' and msg['sender'] == player_name for msg in db_messages)
                
                leave_room(room_id)
                del room.players[request.sid]
                
                # Only notify if player had actually sent messages (was actively playing)
                if has_player_messages:
                    leave_msg = {
                        'type': 'system',
                        'message': f'{player_name} 离开了游戏',
                        'timestamp': datetime.now().isoformat()
                    }
                    save_message_to_db(room_id, 'system', '系统', leave_msg['message'])
                    socketio.emit('message', leave_msg, room=room_id)
                break
    
    @socketio.on('get_player_info')
    def handle_get_player_info(data):
        """Get updated player info without reloading all messages"""
        room_id = data.get('room_id')
        room = get_or_load_room(room_id)
        if not room:
            emit('error', {'message': '房间未找到'})
            return
        
        # Get player character information for all players
        players_with_info = []
        for player in room.get_all_participants():
            player_info = {'name': player['name'], 'type': player['type']}
            if player['type'] != 'game_keeper':
                char_data = get_player_character(room_id, player['name'])
                if char_data:
                    player_info['character_background'] = char_data.get('character_background', '')
                    player_info['filtered_attributes'] = char_data.get('filtered_attributes', {}) or {}
                else:
                    player_info['character_background'] = ''
                    player_info['filtered_attributes'] = {}
            players_with_info.append(player_info)
        
        # Send only player info update (not messages)
        emit('player_list_updated', {
            'players': players_with_info
        })
