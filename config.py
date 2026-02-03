"""Configuration and constants for TRPG Chatroom"""
import os
import yaml

# Database configuration
DB_NAME = 'trpg_chat.db'
API_KEY_FILE = 'openai_api_key.txt'
CONFIG_FILE = 'config.yaml'

# Game keeper internal identifier (not configurable)
GAME_KEEPER_NAME = 'game_keeper'
# Game keeper Chinese name for AI player context (hard-coded)
GAME_KEEPER_CHINESE_NAME = '游戏主持人'

# Load configuration from YAML
_config = None

def load_config():
    """Load configuration from YAML file"""
    global _config
    if _config is None:
        if not os.path.exists(CONFIG_FILE):
            raise FileNotFoundError(
                f"Configuration file '{CONFIG_FILE}' not found. "
                f"Please create it with the required configuration structure."
            )
        
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                _config = yaml.safe_load(f)
            
            if _config is None:
                raise ValueError(f"Configuration file '{CONFIG_FILE}' is empty or invalid.")
            
        except yaml.YAMLError as e:
            raise ValueError(f"Error parsing YAML configuration file: {e}")
        except Exception as e:
            raise RuntimeError(f"Error loading configuration file: {e}")
    
    return _config

def get_game_keeper_display_name():
    """Get game keeper display name from config"""
    config = load_config()
    return config['game_keeper']['display_name']

def get_room_config():
    """Get room configuration"""
    config = load_config()
    return config.get('room', {})

# OpenAI configuration
MAX_CONTEXT_TOKENS = 7000  # Reserve ~1200 tokens for response
SYSTEM_PROMPT_RESERVE = 500  # Reserve for system prompt

def read_api_key():
    """Read OpenAI API key from file"""
    try:
        if os.path.exists(API_KEY_FILE):
            with open(API_KEY_FILE, 'r', encoding='utf-8') as f:
                key = f.read().strip()
                if key:
                    return key
        return 'your-openai-api-key-here'
    except Exception as e:
        print(f"Error reading API key file: {e}")
        return 'your-openai-api-key-here'
