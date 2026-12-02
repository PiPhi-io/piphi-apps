from multiprocessing import freeze_support

from piphi_network_waste_collection.native import main

if __name__ == "__main__":
    freeze_support()
    main()
