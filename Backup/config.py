"""
Cấu hình chuẩn sa bàn sân bóng 2D:
Chuẩn hóa theo kích thước thực tế sân Old Trafford — Ngoại hạng Anh (105.0 x 68.0 mét, chuẩn FIFA / UEFA / Opta).
Dùng làm tọa độ đích (Destination Points) cho ma trận Homography và toàn bộ phép đo chiến thuật (mét, m², km/h).
"""

# Kích thước thật sân Old Trafford (Premier League / UEFA Standard):
# Chiều dài X: 0.0 -> 105.0 mét (trái qua phải)
# Chiều rộng Y: 0.0 -> 68.0 mét (trên xuống dưới, tâm sân là (52.5, 34.0))
PITCH_LENGTH = 105.0
PITCH_WIDTH = 68.0

# Vì hệ tọa độ đã chuẩn hóa trực tiếp sang mét (105 x 68 m), hệ số quy đổi đơn vị = 1.0
YARD_TO_M = 1.0

# Danh sách 32 điểm mốc (Landmarks) chuẩn trên sân bóng 105 x 68 m (Tọa độ 2D Bird's-Eye View)
# Bao gồm đầy đủ 4 góc sân, vạch giữa sân, vòng tròn trung tâm (R=9.15m),
# vòng cấm địa 16m50, khu 5m50, chấm phạt đền 11m, giao điểm cung chữ D và khung thành.
PITCH_LANDMARKS_2D = {
    # 1-4: 4 góc sân (Corners)
    "top_left_corner": (0.0, 0.0),
    "bottom_left_corner": (0.0, 68.0),
    "top_right_corner": (105.0, 0.0),
    "bottom_right_corner": (105.0, 68.0),

    # 5-11: Vạch giữa sân & Vòng tròn trung tâm (bán kính 9.15m)
    "halfway_top": (52.5, 0.0),
    "halfway_bottom": (52.5, 68.0),
    "center_spot": (52.5, 34.0),
    "center_circle_top": (52.5, 24.85),
    "center_circle_bottom": (52.5, 43.15),
    "center_circle_left": (43.35, 34.0),
    "center_circle_right": (61.65, 34.0),

    # 12-18: Vòng cấm địa bên trái (Left Penalty Area - 16m50 x 40.32m) & Cung chữ D
    "left_pa_top_left": (0.0, 13.84),
    "left_pa_top_right": (16.5, 13.84),
    "left_pa_bottom_right": (16.5, 54.16),
    "left_pa_bottom_left": (0.0, 54.16),
    "left_penalty_spot": (11.0, 34.0),
    "left_d_top": (16.5, 26.69),       # Giao điểm trên của cung phạt đền (R=9.15m) với vạch 16m50
    "left_d_bottom": (16.5, 41.31),    # Giao điểm dưới của cung phạt đền với vạch 16m50

    # 19-22: Khu 5m50 bên trái (Left Goal Area - 5.5m x 18.32m)
    "left_goal_area_top_left": (0.0, 24.84),
    "left_goal_area_top_right": (5.5, 24.84),
    "left_goal_area_bottom_right": (5.5, 43.16),
    "left_goal_area_bottom_left": (0.0, 43.16),

    # 23-29: Vòng cấm địa bên phải (Right Penalty Area - 16m50 x 40.32m) & Cung chữ D
    "right_pa_top_left": (88.5, 13.84),
    "right_pa_top_right": (105.0, 13.84),
    "right_pa_bottom_left": (88.5, 54.16),
    "right_pa_bottom_right": (105.0, 54.16),
    "right_penalty_spot": (94.0, 34.0),
    "right_d_top": (88.5, 26.69),      # Giao điểm trên cung chữ D bên phải
    "right_d_bottom": (88.5, 41.31),   # Giao điểm dưới cung chữ D bên phải

    # 30-33: Khu 5m50 bên phải (Right Goal Area - 5.5m x 18.32m)
    "right_goal_area_top_left": (99.5, 24.84),
    "right_goal_area_top_right": (105.0, 24.84),
    "right_goal_area_bottom_left": (99.5, 43.16),
    "right_goal_area_bottom_right": (105.0, 43.16),

    # 34-35: Giao điểm kéo dài vạch 16m50 với đường biên dọc trên (Virtual Projective Anchors Y=0.0m)
    "left_pa_touchline_top": (16.5, 0.0),
    "right_pa_touchline_top": (88.5, 0.0),
}

# 5 Hành lang dọc chiến thuật chuẩn châu Âu (5 Vertical Channels trên chiều rộng 68m):
# - Left Wing (Biên trái): 0.0 -> 13.84m
# - Left Half-Space (Hành lang trong trái): 13.84 -> 24.84m
# - Center (Trung lộ): 24.84 -> 43.16m
# - Right Half-Space (Hành lang trong phải): 43.16 -> 54.16m
# - Right Wing (Biên phải): 54.16 -> 68.0m
FIVE_VERTICAL_CHANNELS_Y = [0.0, 13.84, 24.84, 43.16, 54.16, 68.0]
FIVE_CHANNEL_NAMES = [
    "Left Wing",
    "Left Half-Space",
    "Center",
    "Right Half-Space",
    "Right Wing",
]

# 3 Khu vực ngang sân (105m chia 3 = 35m mỗi khu)
THREE_HORIZONTAL_ZONES_X = [0.0, 35.0, 70.0, 105.0]

# Cấu hình mặc định cho bộ lọc YOLO
PERSON_CLASS_ID = 0        # Trong tập COCO, class 0 là 'person'
SPORTS_BALL_CLASS_ID = 32  # Trong tập COCO, class 32 là 'sports ball'

# ---------------------------------------------------------------------------
# Thương hiệu màu sắc FC BARCELONA vs REAL MADRID (El Clásico)
# ---------------------------------------------------------------------------
# Màu theo đội (BGR cho OpenCV). team 0 = FC BARCELONA, team 1 = REAL MADRID, -1 = Trọng tài
TEAM_COLORS_BGR = {
    0: (152, 77, 0),      # FC BARCELONA - Blaugrana Xanh lam đậm (#004D98 -> BGR: 152, 77, 0)
    1: (245, 245, 245),   # REAL MADRID - Trắng Los Blancos (#F5F5F5)
    -1: (0, 230, 255),    # Trọng tài - Vàng
    9: (200, 200, 200),   # Chưa phân đội
}
TEAM_NAMES = {0: "FC Barcelona", 1: "Real Madrid"}
TEAM_COLORS_HEX = {0: "#004D98", 1: "#FFFFFF"}

# Tên lớp của model Roboflow football-players-detection (footballAI / Roboflow Sports):
# ball, goalkeeper, player, referee.
ROBOFLOW_CLASS_ROLES = {"ball": "ball", "goalkeeper": "goalkeeper", "player": "player", "referee": "referee"}
