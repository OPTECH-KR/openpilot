# optech '과속 단속 알림' 1 / 2 (HapticFeedbackWhenSpeedCamera, 현대·기아·제네시스의 차선 이탈 경고를 빌림)
# 과속 단속 카메라 감속이 시작된 때부터 0~1초, 1.5~2.5초에 켠다 (1초 + 쉼 0.5초 + 1초).
# 2026-12-17 optech-hkg 9e7ad940f 와 같음: 예전 0~3초 + 5~8초(모두 8초)는 DN8 HEV 테스터가 너무 길고 무섭다고 함.
# 당근(carrot-wip)은 8초 안에 0.5초씩 다섯 번을 뜻하지만 실제로는 한 프레임만 보냄, 써니·스타는 이런 알림이 없음.
from openpilot.common.realtime import DT_CTRL

SPEED_CAMERA_HAPTIC_ON = ((0.0, 1.0), (1.5, 2.5))  # 감속 시작부터 초
SPEED_CAMERA_HAPTIC_FRAMES = int(round(SPEED_CAMERA_HAPTIC_ON[-1][1] / DT_CTRL))


def speed_camera_haptic(frames_left: int) -> bool:
  """알림이 켜져 있어야 하면 True. frames_left = 알림이 끝날 때까지 남은 프레임 (1 .. SPEED_CAMERA_HAPTIC_FRAMES)"""
  if frames_left <= 0 or frames_left > SPEED_CAMERA_HAPTIC_FRAMES:
    return False
  t = (SPEED_CAMERA_HAPTIC_FRAMES - frames_left) * DT_CTRL + 1e-6
  return any(start <= t < end for start, end in SPEED_CAMERA_HAPTIC_ON)
