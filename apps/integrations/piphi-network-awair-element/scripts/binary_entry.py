from __future__ import annotations

from multiprocessing import freeze_support

from com_piphi_await_element.native import main

if __name__ == "__main__":
    freeze_support()
    main()
