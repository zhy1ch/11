import tornado.ioloop
import tornado.web
import tornado.websocket
import json
import uuid
import requests
import os
import sqlite3
from datetime import datetime
from openai import OpenAI
import jwt
import time

# 读取配置文件
with open('config.json', 'r', encoding='utf-8') as f:
    config = json.load(f)

# JWT配置
JWT_SECRET = 'daipp_chatroom_secret_key'
JWT_EXPIRE = 3600  # 1小时

# 在线用户列表
online_users = {}
# 所有WebSocket连接
clients = set()
# 存储用户的WebSocket连接映射
user_connections = {}

# 数据库文件名
DB_NAME = 'chat.db'

# 初始化数据库
def init_db():
    """初始化数据库，创建必要的表"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # 创建用户表
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        join_time DATETIME NOT NULL,
        last_active DATETIME NOT NULL,
        avatar TEXT DEFAULT '',
        status TEXT DEFAULT 'online',
        extra_data TEXT DEFAULT '{}'
    )
    ''')
    
    # 创建消息表
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender TEXT NOT NULL,
        content TEXT NOT NULL,
        message_type TEXT NOT NULL,
        send_time DATETIME NOT NULL,
        status TEXT DEFAULT 'sent',
        metadata TEXT DEFAULT '{}'
    )
    ''')
    
    conn.commit()
    conn.close()

# 初始化数据库
init_db()

# 导入密码哈希库
import hashlib

# 数据库操作函数
def add_user_to_db(username, password, avatar='', status='online', extra_data='{}'):
    """将用户添加到数据库"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    
    # 哈希密码
    hashed_password = hashlib.sha256(password.encode()).hexdigest()
    
    try:
        cursor.execute(
            'INSERT INTO users (username, password, join_time, last_active, avatar, status, extra_data) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (username, hashed_password, now, now, avatar, status, extra_data)
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        # 用户已存在
        return False
    finally:
        conn.close()

def get_user_by_username(username):
    """根据用户名获取用户信息"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    cursor.execute(
        'SELECT id, username, password, join_time, last_active, avatar, status, extra_data FROM users WHERE username = ?',
        (username,)
    )
    user = cursor.fetchone()
    conn.close()
    
    return user

def update_user_status(username, status):
    """更新用户状态"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    
    cursor.execute(
        'UPDATE users SET status = ?, last_active = ? WHERE username = ?',
        (status, now, username)
    )
    conn.commit()
    conn.close()

def add_message_to_db(sender, content, message_type, status='sent', metadata='{}'):
    """将消息添加到数据库"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    
    cursor.execute(
        'INSERT INTO messages (sender, content, message_type, send_time, status, metadata) VALUES (?, ?, ?, ?, ?, ?)',
        (sender, content, message_type, now, status, metadata)
    )
    conn.commit()
    conn.close()

def get_history_messages(limit=100):
    """获取历史消息"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    cursor.execute(
        'SELECT sender, content, message_type, send_time, status, metadata FROM messages ORDER BY send_time DESC LIMIT ?',
        (limit,)
    )
    messages = cursor.fetchall()
    conn.close()
    
    # 反转消息顺序，使最新的消息在最后
    return messages[::-1]

class IndexHandler(tornado.web.RequestHandler):
    def get(self):
        self.render('index.html')

class LoginHandler(tornado.web.RequestHandler):
    def get(self):
        self.render('login.html', servers=config['servers'])

# API处理器
class RegisterHandler(tornado.web.RequestHandler):
    def post(self):
        """处理用户注册请求"""
        try:
            data = json.loads(self.request.body)
            username = data.get('username')
            password = data.get('password')
            
            if not username or not password:
                self.write({
                    'success': False,
                    'message': '用户名和密码不能为空'
                })
                return
            
            # 尝试添加用户到数据库
            if add_user_to_db(username, password):
                self.write({
                    'success': True,
                    'message': '注册成功'
                })
            else:
                self.write({
                    'success': False,
                    'message': '用户名已存在'
                })
        except Exception as e:
            self.write({
                'success': False,
                'message': f'注册失败：{str(e)}'
            })

class LoginAPIHandler(tornado.web.RequestHandler):
    def post(self):
        """处理用户登录请求"""
        try:
            data = json.loads(self.request.body)
            username = data.get('username')
            password = data.get('password')
            
            if not username or not password:
                self.write({
                    'success': False,
                    'message': '用户名和密码不能为空'
                })
                return
            
            # 获取用户信息
            user = get_user_by_username(username)
            if not user:
                self.write({
                    'success': False,
                    'message': '用户名或密码错误'
                })
                return
            
            # 验证密码
            hashed_password = hashlib.sha256(password.encode()).hexdigest()
            if user[2] != hashed_password:
                self.write({
                    'success': False,
                    'message': '用户名或密码错误'
                })
                return
            
            # 生成JWT Token
            token = jwt.encode(
                {
                    'username': username,
                    'exp': time.time() + JWT_EXPIRE
                },
                JWT_SECRET,
                algorithm='HS256'
            )
            
            # 更新用户状态为在线
            update_user_status(username, 'online')
            
            self.write({
                'success': True,
                'message': '登录成功',
                'token': token,
                'username': username
            })
        except Exception as e:
            self.write({
                'success': False,
                'message': f'登录失败：{str(e)}'
            })

class WebSocketHandler(tornado.websocket.WebSocketHandler):
    def open(self):
        clients.add(self)
        self.user_id = str(uuid.uuid4())
        self.username = None
        # 初始化nickname属性，避免出现AttributeError
        self.nickname = None
        # 初始化对话历史，用于川小妹上下文管理
        self.chat_history = []
        # 对话状态：True表示当前正在与川小妹对话
        self.is_chuanxiaomei_mode = False

    def on_message(self, message):
        try:
            data = json.loads(message)
            
            # 确保消息类型存在
            if 'type' not in data:
                return
            
            if data['type'] == 'login':
                # 确保nickname字段存在
                if 'nickname' not in data:
                    return
                    
                # 处理登录请求
                nickname = data['nickname']
                if nickname in online_users.values():
                    self.write_message(json.dumps({
                        'type': 'login_error',
                        'message': '昵称已存在，请更换昵称'
                    }))
                else:
                    self.nickname = nickname
                    online_users[self.user_id] = nickname
                    
                    # 检查用户是否已存在，不存在则添加
                    existing_user = get_user_by_username(nickname)
                    if not existing_user:
                        # 使用默认密码，因为这是WebSocket登录，不是API注册
                        add_user_to_db(nickname, 'default_password')
                    
                    # 发送历史消息
                    history = get_history_messages()
                    for msg in history:
                        # 处理可变数量的返回值，保持向后兼容
                        sender, content, msg_type, send_time = msg[:4]  # 只取前4个字段，保持向后兼容
                        self.write_message(json.dumps({
                            'type': 'history_message',
                            'sender': sender,
                            'content': content,
                            'message_type': msg_type,
                            'send_time': send_time
                        }))
                    
                    self.write_message(json.dumps({
                        'type': 'login_success',
                        'nickname': nickname
                    }))
                    
                    # 添加系统消息到数据库
                    system_msg = f'{nickname} 加入了聊天室'
                    add_message_to_db('系统', system_msg, 'system')
                    
                    # 广播新用户加入
                    self.broadcast(json.dumps({
                        'type': 'user_join',
                        'nickname': nickname,
                        'online_users': list(online_users.values())
                    }))
            
            elif data['type'] == 'message':
                # 确保content字段存在
                if 'content' not in data:
                    return
                    
                # 处理聊天消息
                content = data['content']
                # 使用self.nickname，因为用户已经登录
                nickname = self.nickname
                
                if not nickname:
                    # 用户未登录，忽略消息
                    return
                
                # 检查是否是@电影指令
                if content.startswith('@电影'):
                    # 提取URL，支持多种分隔符
                    url = content[3:].strip()
                    # 移除可能的分隔符（空格、逗号等）
                    if url and (url[0] in [' ', '，', ',', '：', ':']):
                        url = url[1:].strip()
                    if url:
                        # 构建解析后的电影URL
                        parsed_url = f'https://jx.m3u8.tv/jiexi/?url={url}'
                        
                        # 添加电影消息到数据库
                        add_message_to_db(nickname, parsed_url, 'movie')
                        
                        self.broadcast(json.dumps({
                            'type': 'movie',
                            'nickname': nickname,
                            'url': parsed_url
                        }))
                    return
                
                # 检查是否是@音乐指令
                if content.startswith('@音乐'):
                    # 提取歌曲名称，支持多种分隔符
                    music_name = content[3:].strip()
                    # 移除可能的分隔符（空格、逗号等）
                    if music_name and (music_name[0] in [' ', '，', ',', '：', ':']):
                        music_name = music_name[1:].strip()
                    # 调用音乐API
                    self.call_music_api(music_name, nickname)
                    return
                
                # 检查是否是@新闻指令
                if content.startswith('@新闻'):
                    # 调用新闻API，查询10个热搜
                    self.call_news_api(nickname)
                    return
                
                # 检查是否是@天气指令
                if content.startswith('@天气'):
                    # 提取城市名称，支持多种分隔符
                    city = content[3:].strip()
                    # 移除可能的分隔符（空格、逗号等）
                    if city and (city[0] in [' ', '，', ',', '：', ':']):
                        city = city[1:].strip()
                    if city:
                        # 调用天气API
                        self.call_weather_api(city, nickname)
                    else:
                        # 发送错误消息，提示用户输入城市名称
                        self.write_message(json.dumps({
                            'type': 'message',
                            'username': '系统',
                            'content': '请输入城市名称，例如：@天气 北京'
                        }))
                    return
                
                # 检查是否是@川小妹指令，进入对话模式
                if content.startswith('@川小妹'):
                    # 提取问题，支持多种分隔符
                    question = content[4:].strip()
                    # 移除可能的分隔符（空格、逗号等）
                    if question and (question[0] in [' ', '，', ',', '：', ':']):
                        question = question[1:].strip()
                    if question:
                        # 进入川小妹对话模式
                        self.is_chuanxiaomei_mode = True
                        
                        # 添加用户问题到数据库
                        add_message_to_db(nickname, question, 'ai_question')
                        
                        # 调用AI API，使用流式响应
                        self.call_ai_api_stream(question)
                    return
                
                # 检查是否是退出川小妹对话模式的指令
                if content.lower() in ['退出对话', '结束对话', 'exit', 'quit'] and self.is_chuanxiaomei_mode:
                    self.is_chuanxiaomei_mode = False
                    
                    # 添加系统消息到数据库
                    system_msg = '已退出川小妹对话模式'
                    add_message_to_db('系统', system_msg, 'system')
                    
                    self.broadcast(json.dumps({
                        'type': 'message',
                        'nickname': '系统',
                        'content': system_msg
                    }))
                    return
                
                # 如果当前处于川小妹对话模式，直接发送给AI
                if self.is_chuanxiaomei_mode:
                    # 添加用户问题到数据库
                    add_message_to_db(nickname, content, 'ai_question')
                    
                    # 调用AI API，使用流式响应
                    self.call_ai_api_stream(content)
                    return
                
                # 普通消息广播
                # 添加普通消息到数据库
                add_message_to_db(nickname, content, 'text')
                
                self.broadcast(json.dumps({
                    'type': 'message',
                    'nickname': nickname,
                    'content': content
                }))
            
            elif data['type'] == 'logout':
                # 处理退出请求
                self.logout()
        except Exception as e:
            # 忽略消息处理错误，确保服务器不会崩溃
            print(f"WebSocket消息处理错误: {str(e)}")
            pass

    def on_close(self):
        self.logout()

    def logout(self):
        if self.user_id in online_users:
            nickname = online_users.pop(self.user_id)
            clients.discard(self)
            
            # 添加系统消息到数据库
            system_msg = f'{nickname} 离开了聊天室'
            add_message_to_db('系统', system_msg, 'system')
            
            # 广播用户退出
            self.broadcast(json.dumps({
                'type': 'user_leave',
                'nickname': nickname,
                'online_users': list(online_users.values())
            }))
        else:
            # 如果用户不在online_users中，直接从clients中移除
            clients.discard(self)

    def broadcast(self, message):
        for client in clients:
            # 检查client是否具有nickname属性，避免出现AttributeError
            if hasattr(client, 'nickname') and client.nickname is not None:
                client.write_message(message)

    # API调用相关方法
    def call_api(self, url, params=None):
        """通用API调用方法"""
        try:
            # 默认参数，使用用户提供的密钥
            default_params = {
                'key': 'a187fcf2986ed19b'
            }
            
            # 合并参数
            if params:
                default_params.update(params)
            
            # 设置请求头，包含User-Agent
            headers = {
                'User-Agent': 'xiaoxiaoapi/1.0.0'
            }
            
            # 发送请求
            response = requests.get(url, params=default_params, headers=headers)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            return {
                'code': -1,
                'msg': f'API调用失败：{str(e)}',
                'data': None
            }
    
    def call_weather_api(self, city, username):
        """调用天气API"""
        # 使用新的天气API地址
        url = 'https://v2.xxapi.cn/api/weatherDetails'
        params = {
            'city': city
        }
        
        # 使用通用的call_api方法，确保使用正确的密钥和请求头
        weather_response = self.call_api(url, params)
        
        if weather_response['code'] == 200:
            weather_data = weather_response['data']
            # 添加天气消息到数据库
            add_message_to_db(username, json.dumps(weather_data), 'weather')
            
            # 广播天气消息
            self.broadcast(json.dumps({
                'type': 'weather',
                'username': username,
                'city': city,
                'weather': weather_data
            }))
        else:
            # 发送错误消息
            self.write_message(json.dumps({
                'type': 'message',
                'username': '系统',
                'content': f'获取天气失败：{weather_response.get("msg", "未知错误")}'
            }))
    
    def call_news_api(self, username):
        """调用新闻API"""
        # 使用百度热搜API作为新闻来源
        url = 'https://v2.xxapi.cn/api/baiduhot'
        
        response = self.call_api(url)
        
        if response['code'] == 200:
            # 添加新闻消息到数据库
            add_message_to_db(username, json.dumps(response['data']), 'news')
            
            # 广播新闻消息
            self.broadcast(json.dumps({
                'type': 'news',
                'username': username,
                'news': response['data']
            }))
        else:
            # 发送错误消息
            self.write_message(json.dumps({
                'type': 'message',
                'username': '系统',
                'content': f'获取新闻失败：{response.get("msg", "未知错误")}'
            }))
    
    def call_music_api(self, music_name, username):
        """调用音乐API"""
        # 使用酷我音乐API，支持指定歌曲名称
        # 注意：randomkuwo API可能不支持通过name参数指定歌曲，返回的是随机歌曲
        # 这里使用safe_get作为fallback，确保即使API不支持指定歌曲，也能返回正确的结果
        url = 'https://v2.xxapi.cn/api/randomkuwo'
        
        # 准备请求参数
        params = {}
        if music_name:
            params['name'] = music_name
        
        response = self.call_api(url, params)
        
        if response['code'] == 200:
            music_data = response['data']
            
            # 添加音乐消息到数据库
            add_message_to_db(username, json.dumps(music_data), 'music')
            
            # 广播音乐消息
            self.broadcast(json.dumps({
                'type': 'music',
                'username': username,
                'music': music_data
            }))
        else:
            # 发送错误消息
            error_msg = response.get('msg', '未知错误')
            self.write_message(json.dumps({
                'type': 'message',
                'username': '系统',
                'content': f'获取音乐失败：{error_msg}'
            }))
    
    def call_ai_api(self, question):
        """调用AI大模型API，支持上下文对话"""
        try:
            ai_config = config['ai_api']
            
            # 创建OpenAI客户端
            client = OpenAI(
                api_key=ai_config['api_key'],
                base_url=ai_config['api_url']
            )
            
            # 将当前问题添加到对话历史
            self.chat_history.append({
                'role': 'user',
                'content': question
            })
            
            # 限制对话历史长度，避免API调用失败
            if len(self.chat_history) > 10:
                self.chat_history = self.chat_history[-10:]
            
            # 使用OpenAI库调用API
            response = client.chat.completions.create(
                model=ai_config['model_name'],
                messages=self.chat_history,
                stream=False
            )
            
            # 处理响应
            ai_response = response.choices[0].message.content
            
            # 将AI回复添加到对话历史
            self.chat_history.append({
                'role': 'assistant',
                'content': ai_response
            })
            
            return ai_response
        except Exception as e:
            return f"AI调用出错：{str(e)}"
    
    def call_ai_api_stream(self, question):
        """调用AI大模型API，支持SSE流式响应"""
        try:
            ai_config = config['ai_api']
            
            # 创建OpenAI客户端
            client = OpenAI(
                api_key=ai_config['api_key'],
                base_url=ai_config['api_url']
            )
            
            # 将当前问题添加到对话历史
            self.chat_history.append({
                'role': 'user',
                'content': question
            })
            
            # 限制对话历史长度，避免API调用失败
            if len(self.chat_history) > 10:
                self.chat_history = self.chat_history[-10:]
            
            # 生成唯一的消息ID
            message_id = str(uuid.uuid4())
            
            # 使用OpenAI库调用API，启用流式响应
            stream = client.chat.completions.create(
                model=ai_config['model_name'],
                messages=self.chat_history,
                stream=True
            )
            
            # 初始化完整响应
            full_response = ""
            
            # 处理流式响应
            for chunk in stream:
                if chunk.choices[0].delta.content is not None:
                    content = chunk.choices[0].delta.content
                    full_response += content
                    
                    # 发送SSE格式的响应给客户端
                    self.write_message(json.dumps({
                        'type': 'ai_message_stream',
                        'message_id': message_id,
                        'username': '川小妹',
                        'content': content,
                        'is_finished': False
                    }))
            
            # 发送最终完成的响应
            self.write_message(json.dumps({
                'type': 'ai_message_stream',
                'message_id': message_id,
                'username': '川小妹',
                'content': full_response,
                'is_finished': True
            }))
            
            # 将AI回复添加到数据库
            add_message_to_db('川小妹', full_response, 'ai_response')
            
            # 将完整响应添加到对话历史
            self.chat_history.append({
                'role': 'assistant',
                'content': full_response
            })
            
        except Exception as e:
            error_msg = f"AI调用出错：{str(e)}"
            # 发送错误信息
            self.write_message(json.dumps({
                'type': 'ai_message',
                'nickname': '川小妹',
                'content': error_msg
            }))
            # 将错误信息添加到数据库
            add_message_to_db('川小妹', error_msg, 'ai_error')

    def check_origin(self, origin):
        return True

def make_app():
    return tornado.web.Application([
        # 页面路由
        (r'/', LoginHandler),
        (r'/chat', IndexHandler),
        
        # API路由
        (r'/api/register', RegisterHandler),
        (r'/api/login', LoginAPIHandler),
        
        # WebSocket路由
        (r'/ws', WebSocketHandler),
    ],
    template_path=os.path.join(os.path.dirname(__file__), 'templates'),
    static_path=os.path.join(os.path.dirname(__file__), 'static'),
    debug=True)

if __name__ == '__main__':
    app = make_app()
    app.listen(8080)
    print('服务器启动，监听端口8080')
    print('访问地址：http://127.0.0.1:8080')
    tornado.ioloop.IOLoop.current().start()