import pytest
import sys
import os

os.chdir(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA")
print(f"Running pytest from {os.getcwd()}")
ret = pytest.main(["-v", "tests/"])
print(f"Pytest return code: {ret}")
sys.exit(ret)
