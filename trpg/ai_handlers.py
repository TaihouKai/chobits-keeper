"""AI handlers for game keeper and AI players"""
import json
import tiktoken
import re
from datetime import datetime
from openai import OpenAI
from flask_socketio import emit

from trpg.config import (
    read_api_key, MAX_CONTEXT_TOKENS,
    get_game_keeper_display_name, GAME_KEEPER_CHINESE_NAME,
    get_prompts
)
from trpg.database import (
    get_messages_from_db, save_message_to_db, get_secret_info, save_secret_info,
    save_player_character, get_player_character, update_filtered_attributes
)
from trpg.models import GameRoom

# OpenAI API client
openai_client = OpenAI(api_key=read_api_key())

# Token encoding for GPT-4
encoding = tiktoken.encoding_for_model("gpt-4")

def count_tokens(text):
    """Count tokens in text using tiktoken"""
    return len(encoding.encode(text))

def trim_messages_to_fit_context(messages, system_prompt, max_tokens):
    """
    Trim messages from oldest to newest until total tokens fit within limit.
    Always keeps the most recent player message.
    """
    # Count system prompt tokens
    system_tokens = count_tokens(system_prompt)
    available_tokens = max_tokens - system_tokens
    
    # Start with all messages
    trimmed_messages = messages.copy()
    
    # Calculate total tokens (messages are dicts with 'content' key)
    total_tokens = sum(count_tokens(msg['content']) for msg in trimmed_messages)
    
    # Remove oldest messages until we fit
    # Always keep the last message (current player message)
    while total_tokens > available_tokens and len(trimmed_messages) > 1:
        # Remove the oldest message (first in list)
        removed = trimmed_messages.pop(0)
        total_tokens -= count_tokens(removed['content'])
    
    return trimmed_messages

def get_game_keeper_prompt(room: GameRoom):
    """Generate system prompt for game keeper"""
    prompts_config = get_prompts()
    gk_prompts = prompts_config.get('game_keeper', {})
    
    rules_text = room.rules if room.rules else "Use standard TRPG rules appropriate for the story. If players ask about rules, explain them clearly."
    
    # Get secret info
    secret_info = get_secret_info(room.room_id)
    secret_info_text = ""
    if secret_info:
        secret_info_text = "\n\nSecret Information (DO NOT reveal to players, even if asked):\n"
        for key, value in secret_info.items():
            secret_info_text += f"- {key}: {value}\n"
    
    # Get player character information (both human and AI players)
    player_info = []
    for player in room.players.values():
        char_data = get_player_character(room.room_id, player['name'])
        if char_data:
            filtered_attrs = char_data.get('filtered_attributes', {})
            background = char_data.get('character_background', '')
            if filtered_attrs:
                attrs_str = ", ".join([f"{k}: {v}" for k, v in filtered_attrs.items()])
                player_info.append(f"- {player['name']} ({player['type']}): {attrs_str}")
                if background:
                    player_info.append(f"  Background: {background[:200]}...")  # Truncate long backgrounds
            elif background:
                player_info.append(f"- {player['name']} ({player['type']}): {background[:200]}...")
            else:
                player_info.append(f"- {player['name']} ({player['type']}): Character being created")
    
    player_info_text = "\n".join(player_info) if player_info else "No player character information yet."
    
    # Build prompt from config
    role_desc = gk_prompts.get('role_description', '')
    attr_mgmt = gk_prompts.get('attribute_management', '')
    instructions = gk_prompts.get('important_instructions', '')
    
    prompt = f"""{role_desc}

Background Story:
{room.background}

Rules:
{rules_text}
{secret_info_text}
Players in this game: {', '.join([p['name'] for p in room.players.values()])}

Player Character Information:
{player_info_text}

{attr_mgmt}

{instructions}"""
    
    return prompt

def analyze_player_character(room: GameRoom, player_name: str, character_background: str, socketio=None):
    """Analyze player character and filter useful attributes based on rules and background"""
    try:
        prompts_config = get_prompts()
        analyzer_prompt_template = prompts_config.get('character_analyzer', {}).get('prompt', '')
        
        rules_text = room.rules if room.rules else "Use standard TRPG rules appropriate for the story."
        
        analysis_prompt = analyzer_prompt_template.format(
            background=room.background,
            rules=rules_text,
            character_background=character_background
        )

        response = openai_client.chat.completions.create(
            model="gpt-4",
            messages=[
                {'role': 'system', 'content': 'You are a TRPG character analyzer. Return only valid JSON.'},
                {'role': 'user', 'content': analysis_prompt}
            ],
            temperature=0.3,
            max_tokens=500
        )
        
        filtered_attrs_json = response.choices[0].message.content.strip()
        # Try to parse JSON
        try:
            filtered_attrs = json.loads(filtered_attrs_json)
            update_filtered_attributes(room.room_id, player_name, filtered_attrs)
        except:
            # If JSON parsing fails, save as empty dict
            update_filtered_attributes(room.room_id, player_name, {})
        
        # Emit player info update so clients can refresh player list with updated info
        if socketio:
            char_data = get_player_character(room.room_id, player_name)
            # Determine player type
            player_type = 'human'
            for p in room.players.values():
                if p['name'] == player_name:
                    player_type = p['type']
                    break
            
            player_info = {
                'name': player_name,
                'type': player_type,
                'character_background': char_data.get('character_background', '') if char_data else '',
                'filtered_attributes': char_data.get('filtered_attributes', {}) or {} if char_data else {}
            }
            socketio.emit('player_info_updated', {'player': player_info}, room=room.room_id)
            
    except Exception as e:
        print(f"Error analyzing player character: {e}")

def get_game_keeper_response(room: GameRoom, player_message: str, player_name: str, socketio):
    """
    Get response from OpenAI game keeper.
    
    Chat history management:
    - All messages are stored in SQLite database
    - Full chat history is sent to OpenAI for complete context
    - If context window exceeds limit, oldest messages are trimmed
    """
    try:
        # Get system prompt
        system_prompt = get_game_keeper_prompt(room)
        
        # Get character information for the asking player (if it's a question)
        player_char_info = ""
        if player_name:
            char_data = get_player_character(room.room_id, player_name)
            if char_data:
                background = char_data.get('character_background', '')
                filtered_attrs = char_data.get('filtered_attributes', {}) or {}
                if background or filtered_attrs:
                    player_char_info = f"\n\nAsking Player ({player_name}) Character Information:"
                    if background:
                        player_char_info += f"\nBackground: {background}"
                    if filtered_attrs:
                        attrs_str = ", ".join([f"{k}: {v}" for k, v in filtered_attrs.items()])
                        player_char_info += f"\nAttributes: {attrs_str}"
        
        # Add player character info to system prompt if available
        if player_char_info:
            system_prompt += player_char_info
        
        system_message = {'role': 'system', 'content': system_prompt}
        
        # Get all messages from database (includes the current message we just saved)
        db_messages = get_messages_from_db(room.room_id)
        
        # Convert to OpenAI format
        messages = [system_message]
        
        # Check if the current player_message is already in db_messages
        # If not, add it explicitly to ensure it's included in context
        current_message_included = False
        for msg in db_messages:
            if msg['type'] == 'player' and msg['sender'] == player_name and msg['message'] == player_message:
                current_message_included = True
                break
        
        for msg in db_messages:
            if msg['type'] == 'player':
                messages.append({
                    'role': 'user',
                    'content': f"{msg['sender']}: {msg['message']}"
                })
            elif msg['type'] == 'game_keeper':
                messages.append({
                    'role': 'assistant',
                    'content': msg['message']
                })
            # Skip system messages in OpenAI context
        
        # If current message wasn't in database yet, add it explicitly
        if not current_message_included and player_message:
            messages.append({
                'role': 'user',
                'content': f"{player_name}: {player_message}"
            })
        
        # Trim messages if context window is exceeded
        # Exclude system message (index 0) for trimming calculation
        conversation_messages = messages[1:]  # All messages except system
        trimmed_conversation = trim_messages_to_fit_context(
            conversation_messages,
            system_prompt,
            MAX_CONTEXT_TOKENS
        )
        
        # Reconstruct with system message at the beginning
        final_messages = [system_message] + trimmed_conversation
        
        response = openai_client.chat.completions.create(
            model="gpt-4",
            messages=final_messages,
            temperature=0.8,
            max_tokens=500
        )
        
        keeper_message = response.choices[0].message.content
        
        # Extract and save secret info if present
        secret_pattern = r'\[SECRET:\s*([^=]+)=([^\]]+)\]'
        secrets_found = re.findall(secret_pattern, keeper_message)
        for key, value in secrets_found:
            save_secret_info(room.room_id, key.strip(), value.strip())
            # Remove secret markers from displayed message
            keeper_message = re.sub(secret_pattern, '', keeper_message).strip()
        
        # Extract and save attribute info if present
        attribute_pattern = r'\[ATTRIBUTE:\s*([^.]+)\.([^=]+)=([^\]]+)\]'
        attributes_found = re.findall(attribute_pattern, keeper_message)
        attributes_updated = False
        for player_name, attr_name, attr_value in attributes_found:
            # Get existing character data
            char_data = get_player_character(room.room_id, player_name.strip())
            if char_data:
                filtered_attrs = char_data.get('filtered_attributes', {}) or {}
                filtered_attrs[attr_name.strip()] = attr_value.strip()
                update_filtered_attributes(room.room_id, player_name.strip(), filtered_attrs)
                attributes_updated = True
            # Remove attribute markers from displayed message
            keeper_message = re.sub(attribute_pattern, '', keeper_message).strip()
        
        # If attributes were updated, emit event to refresh UI
        if attributes_updated and socketio:
            socketio.emit('player_info_updated', {'room_id': room.room_id}, room=room.room_id)
        
        game_keeper_display = get_game_keeper_display_name()
        
        msg = {
            'type': 'game_keeper',
            'sender': game_keeper_display,
            'message': keeper_message,
            'timestamp': datetime.now().isoformat()
        }
        
        # Save to database
        save_message_to_db(room.room_id, 'game_keeper', game_keeper_display, keeper_message)
        socketio.emit('message', msg, room=room.room_id)
        
        # Reset turn commits when game keeper speaks (new turn starts)
        room.reset_turn_commits()
        socketio.emit('turn_status_update', {
            'committed_players': [],
            'total_players': len(room.get_all_player_names()),
            'all_committed': False
        }, room=room.room_id)
        
        # Trigger AI players to proactively act after game keeper narration
        # This happens after game keeper speaks, so AI players should take their turn
        trigger_ai_players_proactive_action(room, socketio)
        
    except Exception as e:
        error_msg = {
            'type': 'system',
            'message': f'获取游戏主持人回复时出错：{str(e)}',
            'timestamp': datetime.now().isoformat()
        }
        save_message_to_db(room.room_id, 'system', '系统', error_msg['message'])
        socketio.emit('message', error_msg, room=room.room_id)

def get_ai_player_prompt(room: GameRoom, ai_player_name: str):
    """Generate system prompt for AI player"""
    prompts_config = get_prompts()
    ai_prompts = prompts_config.get('ai_player', {})
    
    rules_text = room.rules if room.rules else "Use standard TRPG rules appropriate for the story."
    human_players = [p['name'] for p in room.players.values() if p['type'] == 'human']
    ai_players = [p['name'] for p in room.players.values() if p['type'] == 'ai']
    
    # Get character information for other players
    other_players_info = []
    for player in room.players.values():
        if player['name'] != ai_player_name:
            char_data = get_player_character(room.room_id, player['name'])
            if char_data:
                background = char_data.get('character_background', '')
                filtered_attrs = char_data.get('filtered_attributes', {}) or {}
                player_info = f"{player['name']} ({player['type']}):"
                if background:
                    player_info += f" {background[:150]}"
                if filtered_attrs:
                    attrs_str = ", ".join([f"{k}: {v}" for k, v in list(filtered_attrs.items())[:5]])
                    player_info += f" [Attributes: {attrs_str}]"
                other_players_info.append(player_info)
    
    other_players_text = "\n".join([f"- {info}" for info in other_players_info]) if other_players_info else "No other players yet."
    
    role_desc = ai_prompts.get('role_description', '').format(ai_player_name=ai_player_name)
    role_instructions = ai_prompts.get('role_instructions', '')
    
    prompt = f"""{role_desc}

Background Story:
{room.background}

Rules:
{rules_text}

Other Players and Their Character Information:
{other_players_text}

{role_instructions}"""
    
    return prompt

def generate_ai_player_character(room: GameRoom, ai_player_name: str, socketio=None):
    """Generate character background for AI player based on game story"""
    try:
        prompts_config = get_prompts()
        rules_text = room.rules if room.rules else "Use standard TRPG rules appropriate for the story."
        
        # Get existing human players to avoid duplicates
        existing_players = [p['name'] for p in room.players.values() if p['type'] == 'human']
        existing_ai_players = [p['name'] for p in room.players.values() if p['type'] == 'ai']
        
        generation_prompt = f"""You are creating a character for an AI player in a TRPG game.

Game Background Story:
{room.background}

Game Rules:
{rules_text}

Existing Players:
- Human players: {', '.join(existing_players) if existing_players else 'None'}
- Other AI players: {', '.join([p for p in existing_ai_players if p != ai_player_name]) if existing_ai_players else 'None'}

Your task:
Create a character background for {ai_player_name} that:
1. Fits naturally into the game's background story
2. Is distinct from existing players
3. Has appropriate attributes, skills, and characteristics for the game setting
4. Includes a name, background, personality, and relevant stats/skills

Return the character information in a clear format like:
姓名：[Character Name]
背景：[Background story]
性格：[Personality]
属性：[Attributes and stats]
技能：[Skills and abilities]

Make it detailed and interesting, suitable for role-playing."""

        response = openai_client.chat.completions.create(
            model="gpt-4",
            messages=[
                {'role': 'system', 'content': 'You are a TRPG character creator. Create interesting and fitting characters for the game.'},
                {'role': 'user', 'content': generation_prompt}
            ],
            temperature=0.8,
            max_tokens=400
        )
        
        character_background = response.choices[0].message.content.strip()
        
        # Save AI player character
        save_player_character(room.room_id, ai_player_name, character_background)
        
        # Analyze and filter attributes (this will emit player_info_updated event)
        analyze_player_character(room, ai_player_name, character_background, socketio)
        
        return character_background
        
    except Exception as e:
        print(f"Error generating AI player character: {e}")
        # Fallback: create a basic character
        basic_background = f"{ai_player_name}是一个在{room.background[:50]}...世界中活动的角色。"
        save_player_character(room.room_id, ai_player_name, basic_background)
        return basic_background

def initialize_ai_players(room: GameRoom, socketio=None):
    """Initialize AI players after first human joins"""
    for i in range(room.num_ai_players):
        ai_socket_id = f'ai_player_{i}_{room.room_id}'
        ai_player_name = f'AI 玩家 {i+1}'
        room.add_player(ai_socket_id, ai_player_name, 'ai')
        
        # Generate character background for AI player
        generate_ai_player_character(room, ai_player_name, socketio)

def trigger_ai_players_response(room: GameRoom, message: str, sender_name: str = None, socketio=None):
    """Trigger AI players to respond to messages"""
    # Get all AI players
    ai_players = [p for p in room.players.values() if p['type'] == 'ai']
    
    for ai_player in ai_players:
        ai_player_name = ai_player['name']
        # Don't respond to own messages
        if sender_name == ai_player_name:
            continue
        
        # Get all messages for context
        db_messages = get_messages_from_db(room.room_id)
        
        # Build context
        system_prompt = get_ai_player_prompt(room, ai_player_name)
        
        # Add character information for the sender if available
        if sender_name:
            char_data = get_player_character(room.room_id, sender_name)
            if char_data:
                background = char_data.get('character_background', '')
                filtered_attrs = char_data.get('filtered_attributes', {}) or {}
                if background or filtered_attrs:
                    sender_info = f"\n\nMessage Sender ({sender_name}) Character Information:"
                    if background:
                        sender_info += f"\nBackground: {background}"
                    if filtered_attrs:
                        attrs_str = ", ".join([f"{k}: {v}" for k, v in filtered_attrs.items()])
                        sender_info += f"\nAttributes: {attrs_str}"
                    system_prompt += sender_info
        
        messages = [{'role': 'system', 'content': system_prompt}]
        
        # Add all conversation history (will be trimmed if exceeds token limit)
        # Use hard-coded Chinese name for AI player context
        for msg in db_messages:
            if msg['type'] == 'game_keeper':
                messages.append({
                    'role': 'user',
                    'content': f"{GAME_KEEPER_CHINESE_NAME}: {msg['message']}"
                })
            elif msg['type'] == 'player':
                if msg['sender'] == ai_player_name:
                    messages.append({
                        'role': 'assistant',
                        'content': msg['message']
                    })
                else:
                    messages.append({
                        'role': 'user',
                        'content': f"{msg['sender']}: {msg['message']}"
                    })
        
        # Add current message if it's from game keeper or another player
        if sender_name and sender_name != ai_player_name:
            current_msg = {
                'role': 'user',
                'content': f"{sender_name}: {message}"
            }
            messages.append(current_msg)
        
        # Trim messages if context window is exceeded
        conversation_messages = messages[1:]  # All messages except system
        trimmed_conversation = trim_messages_to_fit_context(
            conversation_messages,
            system_prompt,
            MAX_CONTEXT_TOKENS
        )
        final_messages = [messages[0]] + trimmed_conversation
        
        # Get AI player response
        try:
            response = openai_client.chat.completions.create(
                model="gpt-4",
                messages=final_messages,
                temperature=0.9,
                max_tokens=200
            )
            
            ai_response = response.choices[0].message.content.strip()
            
            # Remove AI player name prefix if present (e.g., "AI 玩家 1: " or "AI 玩家 1:")
            # The name is already shown in the message header, so remove it from content
            name_prefix_pattern = rf'^{re.escape(ai_player_name)}\s*[:：]\s*'
            ai_response = re.sub(name_prefix_pattern, '', ai_response).strip()
            
            # Save and emit AI player message
            ai_msg = {
                'type': 'player',
                'sender': ai_player_name,
                'message': ai_response,
                'timestamp': datetime.now().isoformat()
            }
            
            save_message_to_db(room.room_id, 'player', ai_player_name, ai_response)
            if socketio:
                socketio.emit('message', ai_msg, room=room.room_id)
                # Note: AI players responding to messages don't auto-commit turns
                # They commit when they proactively act after game keeper narration
                
        except Exception as e:
            print(f"Error getting AI player response: {e}")

def trigger_ai_players_proactive_action(room: GameRoom, socketio=None):
    """Trigger AI players to take proactive actions after game keeper narration"""
    # Get all AI players
    ai_players = [p for p in room.players.values() if p['type'] == 'ai']
    
    # Get the last game keeper message to check for dice roll requests
    db_messages = get_messages_from_db(room.room_id)
    last_gk_message = None
    last_player_message_before_gk = None
    for msg in reversed(db_messages):
        if msg['type'] == 'game_keeper':
            last_gk_message = msg['message']
            break
        elif msg['type'] == 'player' and last_player_message_before_gk is None:
            last_player_message_before_gk = msg
    
    # Check if game keeper's last message is about another player's dice roll result
    # If so, AI players should not automatically respond (they should only respond if explicitly asked)
    is_about_other_player_dice = False
    if last_gk_message and last_player_message_before_gk:
        # Check if the last player message before game keeper was a dice roll
        player_dice_message = last_player_message_before_gk['message']
        if '投掷了' in player_dice_message or '骰子' in player_dice_message:
            # Check if this dice roll was from a human player (not AI)
            dice_player_name = last_player_message_before_gk['sender']
            dice_player = None
            for p in room.players.values():
                if p['name'] == dice_player_name:
                    dice_player = p
                    break
            # If it's a human player's dice roll, AI should not automatically respond
            if dice_player and dice_player.get('type') == 'human':
                is_about_other_player_dice = True
    
    for ai_player in ai_players:
        ai_player_name = ai_player['name']
        
        # Check if game keeper requested this AI player to roll dice
        dice_roll_requested = False
        dice_notation = None
        if last_gk_message:
            # First, try to match explicit pattern: [DICE_ROLL: ... for AI玩家名]
            dice_pattern_explicit = rf'\[DICE_ROLL:\s*([^\]]+?)\s+for\s+{re.escape(ai_player_name)}\]'
            match = re.search(dice_pattern_explicit, last_gk_message, re.IGNORECASE)
            if match:
                dice_roll_requested = True
                dice_notation = match.group(1).strip()
            else:
                # If no explicit pattern, check if game keeper mentioned AI player name
                # and then has a [DICE_ROLL: ...] tag nearby
                # Look for pattern where AI player name is mentioned before [DICE_ROLL:]
                # This handles cases like "AI 玩家 1 雷欧，请骰一个"D100"...[DICE_ROLL: D100]"
                if ai_player_name in last_gk_message:
                    # Find all [DICE_ROLL: ...] tags
                    dice_tags = re.findall(r'\[DICE_ROLL:\s*([^\]]+)\]', last_gk_message, re.IGNORECASE)
                    if dice_tags:
                        # Check if AI player name appears before any dice roll tag
                        # Find the position of AI player name
                        name_pos = last_gk_message.find(ai_player_name)
                        # Find the position of the first [DICE_ROLL: tag after the name
                        dice_tag_pattern = rf'\[DICE_ROLL:\s*([^\]]+)\]'
                        for dice_match in re.finditer(dice_tag_pattern, last_gk_message, re.IGNORECASE):
                            if dice_match.start() > name_pos:
                                # Found a dice roll tag after the AI player name mention
                                dice_roll_requested = True
                                dice_notation = dice_match.group(1).strip()
                                break
        
        # If dice roll is requested, AI player should roll dice instead of taking action
        if dice_roll_requested and dice_notation:
            # Parse dice notation and roll (support both uppercase and lowercase 'd')
            dice_match = re.match(r'(\d*)[dD](\d+)(?:([+-]\d+))?', dice_notation, re.IGNORECASE)
            if dice_match:
                import random
                num_dice = int(dice_match.group(1)) if dice_match.group(1) else 1
                sides = int(dice_match.group(2))
                modifier = int(dice_match.group(3)) if dice_match.group(3) else 0
                
                rolls = [random.randint(1, sides) for _ in range(num_dice)]
                total = sum(rolls) + modifier
                
                # Send dice roll result as a message (this will trigger game keeper response)
                # Format should match client-side format for consistency
                if num_dice == 1:
                    dice_result_message = f"{ai_player_name} 投掷了 {dice_notation}，结果为 {total}"
                else:
                    dice_result_message = f"{ai_player_name} 投掷了 {dice_notation}，结果为 [{' '.join(map(str, rolls))}]"
                    if modifier != 0:
                        dice_result_message += f" {modifier if modifier < 0 else '+' + str(modifier)}"
                    dice_result_message += f" = {total}"
                
                # Save and emit dice roll result
                dice_msg = {
                    'type': 'player',
                    'sender': ai_player_name,
                    'message': dice_result_message,
                    'timestamp': datetime.now().isoformat()
                }
                
                # Save and emit dice roll result
                save_message_to_db(room.room_id, 'player', ai_player_name, dice_result_message)
                if socketio:
                    socketio.emit('message', dice_msg, room=room.room_id)
                    # Trigger game keeper response to dice roll
                    # Use a small delay to ensure message is saved to database before fetching
                    import time
                    time.sleep(0.1)  # Small delay to ensure database write completes
                    get_game_keeper_response(room, dice_result_message, ai_player_name, socketio)
            
            # Don't take action if dice roll was requested - wait for game keeper's response
            continue
        
        # Check if game keeper's last message contains any dice roll request (even if not for this specific AI)
        # If so, AI should wait for dice results before acting
        if last_gk_message and '[DICE_ROLL:' in last_gk_message:
            # Game keeper requested dice rolls, AI should wait for results
            # Don't take action yet
            continue
        
        # If game keeper's message is about another player's dice roll result, AI should not automatically respond
        # AI should only respond if explicitly asked by the human player
        if is_about_other_player_dice:
            # Don't automatically respond to game keeper's narration about other players' dice rolls
            continue
        
        # Get all messages for context
        # Build context
        system_prompt = get_ai_player_prompt(room, ai_player_name)
        messages = [{'role': 'system', 'content': system_prompt}]
        
        # Add all conversation history (will be trimmed if exceeds token limit)
        for msg in db_messages:
            if msg['type'] == 'game_keeper':
                messages.append({
                    'role': 'user',
                    'content': f"{GAME_KEEPER_CHINESE_NAME}: {msg['message']}"
                })
            elif msg['type'] == 'player':
                if msg['sender'] == ai_player_name:
                    messages.append({
                        'role': 'assistant',
                        'content': msg['message']
                    })
                else:
                    messages.append({
                        'role': 'user',
                        'content': f"{msg['sender']}: {msg['message']}"
                    })
        
        # Add instruction to take action
        prompts_config = get_prompts()
        ai_prompts = prompts_config.get('ai_player', {})
        proactive_prompt = ai_prompts.get('proactive_action_prompt', '游戏主持人刚刚完成了叙述。现在请描述你的角色在这一回合中会做什么。')
        
        messages.append({
            'role': 'user',
            'content': proactive_prompt
        })
        
        # Trim messages if context window is exceeded
        conversation_messages = messages[1:]  # All messages except system
        trimmed_conversation = trim_messages_to_fit_context(
            conversation_messages,
            system_prompt,
            MAX_CONTEXT_TOKENS
        )
        final_messages = [messages[0]] + trimmed_conversation
        
        # Get AI player proactive action
        try:
            response = openai_client.chat.completions.create(
                model="gpt-4",
                messages=final_messages,
                temperature=0.9,
                max_tokens=200
            )
            
            ai_response = response.choices[0].message.content.strip()
            
            # Remove AI player name prefix if present (e.g., "AI 玩家 1: " or "AI 玩家 1:")
            # The name is already shown in the message header, so remove it from content
            name_prefix_pattern = rf'^{re.escape(ai_player_name)}\s*[:：]\s*'
            ai_response = re.sub(name_prefix_pattern, '', ai_response).strip()
            
            # Save and emit AI player message
            ai_msg = {
                'type': 'player',
                'sender': ai_player_name,
                'message': ai_response,
                'timestamp': datetime.now().isoformat()
            }
            
            save_message_to_db(room.room_id, 'player', ai_player_name, ai_response)
            if socketio:
                socketio.emit('message', ai_msg, room=room.room_id)
                # Mark AI player as committed for this turn
                if ai_player_name not in room.committed_players_this_turn:
                    room.committed_players_this_turn.add(ai_player_name)
                    # Check if all players have committed
                    if room.all_players_committed():
                        # All players committed, trigger game keeper
                        db_messages = get_messages_from_db(room.room_id)
                        last_gk_index = -1
                        for i in range(len(db_messages) - 1, -1, -1):
                            if db_messages[i]['type'] == 'game_keeper':
                                last_gk_index = i
                                break
                        player_turn_summary = []
                        for i in range(last_gk_index + 1, len(db_messages)):
                            if db_messages[i]['type'] == 'player':
                                player_turn_summary.append(f"{db_messages[i]['sender']}: {db_messages[i]['message']}")
                        turn_input = "\n".join(player_turn_summary) if player_turn_summary else ""
                        get_game_keeper_response(room, turn_input, ai_player_name, socketio)
                    else:
                        # Not all players committed yet, notify
                        commit_msg = {
                            'type': 'system',
                            'message': f'{ai_player_name} 提交了回合 ({len(room.committed_players_this_turn)}/{len(room.get_all_player_names())})',
                            'timestamp': datetime.now().isoformat()
                        }
                        save_message_to_db(room.room_id, 'system', '系统', commit_msg['message'])
                        socketio.emit('message', commit_msg, room=room.room_id)
                        socketio.emit('turn_status_update', {
                            'committed_players': list(room.committed_players_this_turn),
                            'total_players': len(room.get_all_player_names()),
                            'all_committed': False
                        }, room=room.room_id)
            
        except Exception as e:
            print(f"Error getting AI player proactive action: {e}")
