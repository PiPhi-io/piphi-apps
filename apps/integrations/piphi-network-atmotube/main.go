package main

import (
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"strconv"
	"time"

	"github.com/KelvinSan/piphi-network-atmotube/app"
)

func runtimeAddress() (string, error) {
	raw, ok := os.LookupEnv("PORT")
	if !ok {
		raw = "2026"
	}
	port, err := strconv.ParseUint(raw, 10, 16)
	if err != nil || port == 0 {
		return "", fmt.Errorf("PORT must be an integer between 1 and 65535")
	}
	host := ""
	if os.Getenv("PIPHI_RUNTIME_MODE") == "managed" && os.Getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host" {
		host = "127.0.0.1"
	}
	return net.JoinHostPort(host, strconv.Itoa(int(port))), nil
}

func checkHealth(port string) error {
	client := http.Client{
		Timeout: 3 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	response, err := client.Get("http://127.0.0.1:" + port + "/health")
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("health returned %s", response.Status)
	}
	return nil
}

func main() {
	address, err := runtimeAddress()
	if err != nil {
		log.Fatal(err)
	}
	if len(os.Args) == 2 && os.Args[1] == "healthcheck" {
		_, port, err := net.SplitHostPort(address)
		if err != nil {
			log.Fatal(err)
		}
		if err := checkHealth(port); err != nil {
			log.Fatal(err)
		}
		return
	}
	application, err := app.New()
	if err != nil {
		log.Fatal(err)
	}
	if err := application.Router().Run(address); err != nil {
		log.Fatalf("failed to run Atmotube integration: %v", err)
	}
}
