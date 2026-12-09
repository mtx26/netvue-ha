package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/mtx26/netvue-ha/internal/manager"
	"github.com/mtx26/netvue-ha/internal/netvue"
)

func main() {
	os.Exit(run())
}

func run() int {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	return runCommand(ctx, os.Args[1:], netvue.RunSession, netvue.RunContinuous, manager.Run, netvue.RunTalkback)
}

type commandConfig struct {
	source        string
	camera        string
	rtspURL       string
	listenAddress string
	duration      time.Duration
	audioFile     string
	talkDelay     time.Duration
}

func runCommand(
	ctx context.Context,
	args []string,
	runTest func(context.Context, string, string, string, time.Duration) error,
	runContinuous func(context.Context, string, string, string) error,
	runManager func(context.Context, string, string) error,
	talkRunner func(context.Context, string, string, string, time.Duration, string, time.Duration) error,
) int {
	if len(args) == 0 {
		printUsage(os.Stderr)
		return 2
	}

	command := args[0]
	if command == "healthcheck" {
		return checkHealth(ctx, healthURL)
	}
	if command != "test" && command != "run" && command != "serve" && command != "talk" {
		printUsage(os.Stderr)
		return 2
	}
	config, err := parseCommandFlags(command, args[1:])
	if errors.Is(err, flag.ErrHelp) {
		return 0
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 2
	}
	if ctx.Err() != nil {
		return 0
	}

	if command == "test" {
		err = runTest(ctx, config.source, config.camera, config.rtspURL, config.duration)
	} else if command == "run" {
		err = runContinuous(ctx, config.source, config.camera, config.rtspURL)
	} else if command == "serve" {
		err = runManager(ctx, config.source, config.listenAddress)
	} else {
		if talkRunner == nil {
			fmt.Fprintln(os.Stderr, "talkback runner unavailable")
			return 1
		}
		err = talkRunner(ctx, config.source, config.camera, config.rtspURL, config.duration, config.audioFile, config.talkDelay)
	}
	if err != nil {
		if ctx.Err() != nil && errors.Is(err, context.Canceled) {
			return 0
		}
		if command == "serve" {
			slog.Error("Netvue service stopped", "error", err)
		} else {
			slog.Error("Netvue service stopped", "error", netvue.SessionDiagnostic(err))
		}
		return 1
	}
	if command == "serve" {
		slog.Info("Netvue camera manager stopped")
	} else {
		slog.Info("Netvue service stopped", "camera", config.camera)
	}
	return 0
}

func parseCommandFlags(command string, args []string) (commandConfig, error) {
	flags := flag.NewFlagSet(command, flag.ContinueOnError)
	flags.SetOutput(os.Stderr)
	flags.Usage = func() {
		switch command {
		case "serve":
			fmt.Fprint(flags.Output(), "usage: netvue-bridge serve --source IPv4")
		default:
			fmt.Fprintf(flags.Output(), "usage: netvue-bridge %s --source IPv4 --camera IPv4 --rtsp URL", command)
			if command == "test" {
				fmt.Fprint(flags.Output(), " --duration 15s")
			} else if command == "talk" {
				fmt.Fprint(flags.Output(), " --duration 45s --audio clip.aac")
			}
		}
		fmt.Fprintln(flags.Output())
		flags.PrintDefaults()
	}

	var config commandConfig
	flags.StringVar(&config.source, "source", "", "local LAN IPv4 address")
	if command == "serve" {
		flags.StringVar(&config.listenAddress, "listen", "127.0.0.1:8765", "loopback control API address")
	} else {
		flags.StringVar(&config.camera, "camera", "", "Netvue camera IPv4 address")
		flags.StringVar(&config.rtspURL, "rtsp", "", "loopback RTSP URL where the bridge serves the stream")
	}
	if command == "test" || command == "talk" {
		flags.DurationVar(&config.duration, "duration", 0, "positive test session duration")
	}
	if command == "talk" {
		flags.StringVar(&config.audioFile, "audio", "", "experimental pre-encoded AAC-LC ADTS file (maximum 30s)")
		flags.DurationVar(&config.talkDelay, "delay", 0, "delay after first video publication (0 to 10s)")
	}
	if err := flags.Parse(args); err != nil {
		return commandConfig{}, err
	}
	if flags.NArg() != 0 || config.source == "" {
		return commandConfig{}, errors.New("source address is required")
	}
	if command != "serve" && (config.camera == "" || config.rtspURL == "") {
		return commandConfig{}, errors.New("camera and RTSP URL flags are required")
	}
	if command == "test" && config.duration <= 0 {
		return commandConfig{}, errors.New("test duration must be positive")
	}
	if command == "talk" && (config.duration <= 0 || config.duration > 2*time.Minute || config.audioFile == "" || config.talkDelay < 0 || config.talkDelay > 10*time.Second) {
		return commandConfig{}, errors.New("talk requires --audio, --duration between 0 and 2m, and --delay between 0 and 10s")
	}
	return config, nil
}

// healthURL is the status of the bridge served with the stack's --listen.
var healthURL = "http://127.0.0.1:8765/api/v1/status"

// checkHealth is the container healthcheck: the image has no curl, and a
// hung control API leaves Home Assistant and the restart policy blind.
func checkHealth(ctx context.Context, url string) int {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	response.Body.Close()
	if response.StatusCode != http.StatusOK {
		fmt.Fprintln(os.Stderr, "bridge status:", response.Status)
		return 1
	}
	return 0
}

func printUsage(output *os.File) {
	fmt.Fprintln(output, "usage: netvue-bridge <test|run|serve|talk|healthcheck> [flags]")
	fmt.Fprintln(output, "use `netvue-bridge <test|run|serve|talk> --help` for options")
}
