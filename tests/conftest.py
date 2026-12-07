import atexit, os, sys, pathlib, shutil, tempfile, subprocess
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
TEST_DATA_DIR = tempfile.mkdtemp(prefix="esg-platform-tests-")
atexit.register(shutil.rmtree, TEST_DATA_DIR, ignore_errors=True)
os.environ["ESG_DATA_DIR"] = TEST_DATA_DIR
os.environ["ESG_DB_PATH"] = str(pathlib.Path(TEST_DATA_DIR) / "esg.db")
import pytest
import pipeline as P
if not (P.SAMPLES / "ground_truth.json").exists():
    subprocess.run([sys.executable, str(ROOT / "scripts" / "generate_samples.py")], check=True)

@pytest.fixture(scope="session")
def env():
    db, reg, fh = P.setup(TEST_DATA_DIR)
    return db, reg, fh

@pytest.fixture(scope="session")
def run(env):
    db, reg, fh = env
    wid = P.create_and_run(db, reg, fh, P.sample_evidence(), P.SAMPLES / "Customer_ESG_Questionnaire.xlsx")
    return wid
