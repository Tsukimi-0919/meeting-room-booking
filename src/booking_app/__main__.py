"""アプリを起動する：python -m booking_app

自分の PC からだけつながる 127.0.0.1 で、デバッグモードを使わずに動かす。
"""

import sys

from booking_app import create_app

if __name__ == "__main__":
    try:
        app = create_app()
    except RuntimeError as e:  # .env の設定が足りないとき
        sys.exit(str(e))
    app.run(host="127.0.0.1", port=5000, debug=False)
