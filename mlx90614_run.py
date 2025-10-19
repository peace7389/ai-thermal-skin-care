import time
from datetime import datetime
import board
import busio
import adafruit_mlx90614

# Setup I²C bus
i2c = busio.I2C(board.SCL, board.SDA, frequency=100000)

# Initialize MLX90614 sensor
mlx = adafruit_mlx90614.MLX90614(i2c)

# Open a log file in append mode (creates if not exists)
log_file = "temperature_log.txt"

print(f"Logging data to {log_file} (press Ctrl+C to stop)...")

try:
    while True:
        # Current timestamp (ISO format)
        ts = datetime.now().isoformat(timespec="seconds")

        # Read sensor values
        amb = mlx.ambient_temperature
        obj = mlx.object_temperature

        # Create log line
        line = f"{ts}, Ambient={amb:.2f} °C, Object={obj:.2f} °C\n"

        # Print to screen
        # print(line.strip())

        # Append to text file
        with open(log_file, "a") as f:
            f.write(line)

        # Wait 1 second
        time.sleep(1)

except KeyboardInterrupt:
    print("\nStopped by user.")
