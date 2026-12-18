# 照片库路径（你自己的相册目录）
IMAGE_DIR = "./test"

# 数据库路径（建议保持默认）
DB_PATH = "./photos.db"

# VLM 渠道列表（按优先级从高到低排列）
# 当某个渠道返回 429 时，自动尝试下一个渠道
API_CHANNELS = [
    # 推荐（实测可用）：Google AI Studio Gemini OpenAI 兼容接口
    {
        "api_url":    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "api_key":    "YOUR_GEMINI_API_KEY",
        "model_name": "gemini-3.5-flash-lite",
    },
    # 备用：本地 LM Studio 或其他 OpenAI 兼容视觉模型
    # {
    #     "api_url":    "http://127.0.0.1:1234/v1/chat/completions",
    #     "api_key":    "",
    #     "model_name": "qwen3-vl-32b-instruct",
    # },
]

# 每次最多处理多少张的图片（设为 None 表示全量处理）
BATCH_LIMIT = None

# 请求超时时间（秒）
TIMEOUT = 600

# 某个渠道失败后，临时降低其优先级的冷却时间（秒）
# 例如 A 失败、B 成功后，在冷却期内后续照片会优先从 B 开始请求
CHANNEL_FAILOVER_COOLDOWN_SEC = 300

# 为防止照片隐私泄露，建议为下载路径设置一个随机复杂口令
# 修改后请同步更新树莓派端 rpi_photopainter/client_config.json 中的 download_key
DOWNLOAD_KEY = "yourdownloadkey"

# Flask 静态服务
FLASK_HOST = "0.0.0.0"
FLASK_PORT = 8765
# 是否开启照片库 WebUI（前期检验提示词选片效果时使用，跑通后建议关闭）
ENABLE_REVIEW_WEBUI = True

# 离线中文城市名索引，使用 geonames 数据制作
WORLD_CITIES_CSV = "./data/world_cities_zh.csv"

# 网格大小（纬度/经度度数）；越大越快但精度略差。1.0 对大多数场景够用。
CITY_GRID_DEG = 1.0

# 你的“常驻常驻”坐标（用于判断是否为旅行期间照片，从而对评分进行小幅加成）
# 照片 GPS 距离常驻地超过 HOME_RADIUS_KM，则视为“异地”
# 默认值给了深圳市中心附近（不改也能保持原行为的大致效果）
HOME_LAT = 22.543096
HOME_LON = 114.057865
HOME_RADIUS_KM = 60.0

# 最大接受距离（公里），超出则认为“不在任何城市附近”
CITY_MAX_DISTANCE_KM = 100.0

# 墨水屏渲染 BIN 文件输出目录
BIN_OUTPUT_DIR = "./output"

# 自定义字体路径（为空则退回默认字体）
FONT_PATH = ""

# 每日选片“精彩度”阈值
MEMORY_THRESHOLD = 70.0

# 每日挑选的照片数量
DAILY_PHOTO_QUANTITY = 5

# =========================================================
# Waveshare RPi Zero PhotoPainter (7.3" E6 六色墨水屏) 配置
# =========================================================
# 默认摆放方向："landscape"（横屏 800x480）或 "portrait"（竖屏 480x800）
E6_DEFAULT_ORIENTATION = "landscape"

# 每日渲染生成的方向列表：默认同时渲染横竖两版，方便树莓派端一键无感切换
E6_RENDER_ORIENTATIONS = ["landscape", "portrait"]

# E6 抖动调色板模式："calibrated"（按 E6 实测色值校准，照片观感更自然）或 "standard"（标准六色）
E6_PALETTE_MODE = "calibrated"

# 照片区域预处理参数（仅作用于照片，不影响底部黑白文字清晰度）
E6_SATURATION = 1.20
E6_CONTRAST = 1.05
E6_SHARPNESS = 1.10

# 照片裁剪模式："cover"（铺满居中裁剪，无黑边）或 "contain"（完整留白展示）
E6_CROP_MODE = "cover"

# 当“历史上的今天”在窗口期（默认 14 天）内无高分照片时的回退策略：
#   "diverse"      -> 自动跨不同拍摄日期/相册混选高分照片（推荐，避免连续数月停在同一个相册）
#   "nearest_date" -> 向前回溯最近一个有照片的日期（原版行为）
E6_DAILY_FALLBACK_MODE = "diverse"
E6_ON_THIS_DAY_WINDOW_DAYS = 14

# =========================================================
# Spectra 6 E6 中文字体渲染优化 V2（默认保持 legacy 基线兼容）
# =========================================================
# 文字渲染模式（可一键切换对比，随时切回 "legacy" 回退）：
#   "legacy"        -> 原有 Pillow 灰度渲染 + 阈值二值化（默认基线）
#   "pillow_mono"   -> Pillow 原生 1-bit 单色栅格化
#   "freetype_mono" -> FreeType FT_LOAD_TARGET_MONO 单色 Hinting 栅格化 + 逐字回退
#   "supersample"   -> 2x/4x/8x 超采样 + BOX 面积平均 + 覆盖率二值化
#   "bitmap"        -> 原生点阵字体渲染（仅原生字号及整数倍，如 16px / 32px）
E6_TEXT_RENDER_MODE = "legacy"

# 二值化阈值（仅对 legacy / supersample 生效；legacy 默认 165，supersample 推荐从 128 起测试）
E6_TEXT_THRESHOLD = 165

# supersample 超采样倍率：2 | 4 | 8
E6_TEXT_SUPERSAMPLE_SCALE = 4

# 额外字体搜索目录（可放 LXGW WenKai / Noto Sans SC / ChillBitmap 等开源字体）
E6_FONT_DIRS = []

# 可选：按语义角色精细覆盖字体、字号、行距、字距、渲染模式与 E6 前景色索引（0黑 1白 2黄 3红 4蓝 5绿）
# E6_TYPOGRAPHY = {
#     "caption_single": {"font": "lxgw_wenkai_screen", "size": 24, "mode": "freetype_mono", "letter_spacing": 0, "color_index": 0},
#     "caption_multi":  {"font": "lxgw_wenkai_screen", "size": 20, "line_height": 24, "mode": "freetype_mono"},
#     "meta_date":      {"font": "noto_sans_sc_regular", "size": 18, "size_compact": 16, "mode": "freetype_mono"},
#     "meta_location":  {"font": "noto_sans_sc_regular", "size": 18, "size_compact": 16, "mode": "freetype_mono"},
# }
E6_TYPOGRAPHY = {}

# =========================================================
# 第二阶段玩法：AI/本地艺术风格重绘 & 懂天气选片（也可直接在 Web 控制台配置）
# =========================================================
# 艺术风格："none"（原图）| "risograph"（孔版印刷）| "ukiyoe"（浮世绘版画）| "pop_comic"（复古波普漫画）
E6_ART_STYLE = "none"
# 风格引擎："local"（本地免费·离线 1 秒出图）| "ai"（Gemini 图生图·自动缓存，失败自动降级本地）
E6_ART_ENGINE = "local"
# 风格强度："light" | "medium" | "strong"
E6_ART_INTENSITY = "medium"
# 浮世绘右下角朱红落款小印
E6_ART_UKIYOE_SEAL = True
# 可选：AI 图生图模型与独立 Key（留空则自动复用 API_CHANNELS 中的 Gemini Key）
E6_ART_AI_MODEL = "gemini-2.5-flash-image"
E6_ART_AI_DAILY_LIMIT = 2
E6_AI_IMAGE_API_KEY = ""

# 懂天气选片（Open-Meteo 免 Key 实时天气 + 画面语义匹配 + 可选 Gemini 免费 AI 策展）
E6_WEATHER_ENABLED = False
E6_WEATHER_CITY = "上海"
E6_WEATHER_AI_RERANK = True
E6_WEATHER_SHOW_BADGE = True

# =========================================================
# 第三阶段玩法：世界油画展 & 智能柔和构图装裱（也可直接在 Web 控制台配置）
# =========================================================
# 内容源："photos"（我的个人相册）| "paintings"（世界名画·油画展）| "mixed"（相册 + 油画混播）
E6_DISPLAY_SOURCE = "photos"
# 智能构图装裱（同时作用于油画与个人照片，告别生硬裁切）：
#   "portrait_contain" -> 竖图 100% 原比例留白不裁切，横图在横屏下智能铺满
#   "contain"          -> 全部图片 100% 原比例完整显示，多余区域纯白留空（零裁切）
#   "smart_mat"        -> 智能装裱（推荐：比例接近用焦点铺满，竖图/差异大用美术馆卡纸画框完整呈现）
#   "museum_mat"       -> 美术馆卡纸画框（始终 100% 完整展示原画 + 双线细框）
#   "smart_cover"      -> 智能焦点铺满（自动识别画面主体居中裁切）
E6_FRAMING_MODE = "portrait_contain"
# 世界油画流派筛选："all" | "impressionism" | "post_impressionism" | "landscape" | "classical_modern"
E6_PAINTING_GENRE = "all"
# 油画 E6 显色优化强度："light"（柔和原味）| "medium"（均衡油彩，推荐）| "strong"（浓郁厚涂）
E6_PAINTING_ENHANCE = "medium"




