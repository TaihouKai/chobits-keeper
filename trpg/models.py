"""Data models for TRPG Chatroom"""
from trpg.config import get_game_keeper_display_name

class GameRoom:
    def __init__(self, room_id, creator_name, num_players, num_ai_players, background, rules=None):
        self.room_id = room_id
        self.creator_name = creator_name
        self.num_players = num_players
        self.num_ai_players = num_ai_players
        self.background = background
        self.rules = rules
        self.players = {}  # {socket_id: {'name': str, 'type': 'human'|'ai', 'character_background': str}}
        self.game_keeper_active = True  # AI game keeper is always active
        self.last_turn_commit_time = None  # Track when last turn was committed
        self.committing_players = set()  # Track players currently committing turn
        self.committed_players_this_turn = set()  # Track players who have committed this turn
        self.last_game_keeper_message_time = None  # Track when game keeper last spoke
        
    def add_player(self, socket_id, name, player_type='human'):
        # Don't count game keeper as a player
        if len(self.players) < self.num_players:
            self.players[socket_id] = {
                'name': name,
                'type': player_type,
                'role': None
            }
            return True
        return False
    
    def is_full(self):
        return len(self.players) >= self.num_players
    
    def get_all_participants(self):
        """Get all participants including game keeper"""
        game_keeper_display = get_game_keeper_display_name()
        participants = [{'name': f'{game_keeper_display} (AI)', 'type': 'game_keeper'}]
        participants.extend([{'name': p['name'], 'type': p['type']} for p in self.players.values()])
        return participants
    
    def get_all_player_names(self):
        """Get all player names (excluding game keeper)"""
        return [p['name'] for p in self.players.values()]
    
    def reset_turn_commits(self):
        """Reset turn commit tracking when game keeper speaks"""
        self.committed_players_this_turn = set()
        from datetime import datetime
        self.last_game_keeper_message_time = datetime.now()
    
    def all_players_committed(self):
        """Check if all players have committed this turn"""
        all_player_names = set(self.get_all_player_names())
        return all_player_names.issubset(self.committed_players_this_turn)