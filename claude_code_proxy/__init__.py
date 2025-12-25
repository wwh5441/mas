# Claude Code Proxy (CCP)
# 负责上下文压缩和会话管理

from .endpoint import router, init
from .compressor import compress_messages, should_compress
