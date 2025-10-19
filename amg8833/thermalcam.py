import time
import board
import busio
import numpy as np
import cv2
from adafruit_amg88xx import AMG88XX

def init_sensor():
    """센서 초기화 함수 (복구용)"""
    i2c = busio.I2C(board.SCL, board.SDA)
    time.sleep(0.5)
    return AMG88XX(i2c, addr=0x69)

# 초기화
sensor = None
while sensor is None:
    try:
        sensor = init_sensor()
        print("✅ AMG8833 센서 초기화 완료")
    except Exception as e:
        print(f"⚠️ 센서 초기화 실패: {e}")
        time.sleep(1)

cv2.namedWindow("Thermal Camera", cv2.WINDOW_NORMAL)
interp_size = (240, 240)

while True:
    try:
        pixels = np.array(sensor.pixels, dtype=float)
        pixels = np.nan_to_num(pixels)
        pixels = np.flipud(pixels)

        frame = cv2.resize(pixels, interp_size, interpolation=cv2.INTER_CUBIC)

        norm = cv2.normalize(frame, None, 0, 255, cv2.NORM_MINMAX)
        norm = np.uint8(norm)
        heatmap = cv2.applyColorMap(norm, cv2.COLORMAP_JET)

        # 평균 온도 표시 제거됨
        cv2.imshow("Thermal Camera", heatmap)

        key = cv2.waitKey(1) & 0xFF
        if key == ord('q'):
            print("프로그램 종료.")
            break
        elif key == ord('s'):
            filename = "sample.jpg"
            cv2.imwrite(filename, heatmap)
            print(f"💾 이미지 저장 완료 → {filename}")

    except OSError as e:
        print(f"⚠️ I2C 오류 ({e}) → 버스 재설정 중...")
        try:
            sensor = init_sensor()
            print("🔁 센서 복구 성공")
        except Exception as e2:
            print(f"❌ 복구 실패: {e2}")
        time.sleep(1)

    except KeyboardInterrupt:
        print("\n🛑 사용자에 의해 종료됨.")
        break

cv2.destroyAllWindows()
