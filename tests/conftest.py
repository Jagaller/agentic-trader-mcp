"""Point every test at throwaway folders so nothing touches the real data."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="atm-test-")
os.environ.setdefault("ATM_DATA_DIR", os.path.join(_tmp, "data"))
os.environ.setdefault("ATM_OPENBB_DATA_DIR", os.path.join(_tmp, "OpenBBUserData"))
