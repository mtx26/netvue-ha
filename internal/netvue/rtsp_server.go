package netvue

import (
	"fmt"
	"log/slog"
	"net/url"
	"sync"

	"github.com/bluenviron/gortsplib/v5"
	"github.com/bluenviron/gortsplib/v5/pkg/base"
	"github.com/bluenviron/gortsplib/v5/pkg/description"
	"github.com/bluenviron/gortsplib/v5/pkg/format"
	"github.com/pion/rtp"
)

// RTSPServer serves the bridge streams in RTSP over TCP, like an IP camera.
// A camera session publishes each path; an unpublished path answers 404.
// Nobody can publish into it: there is no ANNOUNCE handler.
type RTSPServer struct {
	server *gortsplib.Server
	mu     sync.RWMutex
	paths  map[string]*rtspPath
}

type rtspPath struct {
	stream      *gortsplib.ServerStream
	backchannel BackchannelFunc
}

// BackchannelFunc receives the RTP packets that an RTSP reader sends on the
// ONVIF audio backchannel; speaker identifies the reader's RTSP session.
type BackchannelFunc func(speaker any, packet *rtp.Packet)

// RTSPOutput is the path where a camera session serves its stream.
type RTSPOutput struct {
	Server *RTSPServer
	// Path starts with a slash: rtsp://host:port/name is served at "/name".
	Path string
	// Backchannel, when set, adds an Opus backchannel to the stream.
	Backchannel BackchannelFunc
	// Alias, when set, is a second path serving the same stream.
	Alias string
	// Log receives the messages of the session publishing here, so that they
	// name its camera and stream; nil uses slog.Default().
	Log *slog.Logger
}

func (output RTSPOutput) logger() *slog.Logger {
	if output.Log == nil {
		return slog.Default()
	}
	return output.Log
}

// ListenRTSP starts an RTSP server on a TCP address.
func ListenRTSP(address string) (*RTSPServer, error) {
	server := &RTSPServer{paths: make(map[string]*rtspPath)}
	server.server = &gortsplib.Server{Handler: server, RTSPAddress: address}
	if err := server.server.Start(); err != nil {
		return nil, fmt.Errorf("%w: listen for RTSP readers on %s: %w", ErrVideoFatal, address, err)
	}
	return server, nil
}

// listenRTSPURL serves the path of a loopback RTSP URL on its address.
func listenRTSPURL(rtspURL string) (*RTSPServer, string, error) {
	if err := validateLocalRTSPURL(rtspURL); err != nil {
		return nil, "", err
	}
	parsed, err := url.Parse(rtspURL)
	if err != nil {
		return nil, "", err
	}
	server, err := ListenRTSP(parsed.Host)
	if err != nil {
		return nil, "", err
	}
	return server, parsed.Path, nil
}

func (server *RTSPServer) Close() {
	server.server.Close()
}

// Wait returns when the server stops: after Close, or by itself at its first
// error accepting a connection, after which no reader can connect.
func (server *RTSPServer) Wait() error {
	return server.server.Wait()
}

func (server *RTSPServer) publish(output RTSPOutput, desc *description.Session) (*gortsplib.ServerStream, error) {
	stream := &gortsplib.ServerStream{Server: server.server, Desc: desc}
	if err := stream.Initialize(); err != nil {
		return nil, fmt.Errorf("%w: create RTSP stream: %w", ErrVideoFatal, err)
	}
	paths := output.paths()
	server.mu.Lock()
	defer server.mu.Unlock()
	for _, path := range paths {
		if server.paths[path] != nil {
			stream.Close()
			return nil, fmt.Errorf("%w: RTSP path %s is already published", ErrVideoFatal, path)
		}
	}
	published := &rtspPath{stream: stream, backchannel: output.Backchannel}
	for _, path := range paths {
		server.paths[path] = published
	}
	return stream, nil
}

// unpublish closes the stream; its readers are disconnected and reconnect.
func (server *RTSPServer) unpublish(output RTSPOutput, stream *gortsplib.ServerStream) {
	server.mu.Lock()
	for _, path := range output.paths() {
		if published := server.paths[path]; published != nil && published.stream == stream {
			delete(server.paths, path)
		}
	}
	server.mu.Unlock()
	stream.Close()
}

func (output RTSPOutput) paths() []string {
	if output.Alias == "" {
		return []string{output.Path}
	}
	return []string{output.Path, output.Alias}
}

func (server *RTSPServer) path(path string) *rtspPath {
	server.mu.RLock()
	defer server.mu.RUnlock()
	return server.paths[path]
}

func (server *RTSPServer) OnDescribe(ctx *gortsplib.ServerHandlerOnDescribeCtx) (*base.Response, *gortsplib.ServerStream, error) {
	published := server.path(ctx.Path)
	if published == nil {
		return &base.Response{StatusCode: base.StatusNotFound}, nil, nil
	}
	return &base.Response{StatusCode: base.StatusOK}, published.stream, nil
}

func (server *RTSPServer) OnSetup(ctx *gortsplib.ServerHandlerOnSetupCtx) (*base.Response, *gortsplib.ServerStream, error) {
	published := server.path(ctx.Path)
	// A path republished between two SETUPs has a new stream: describe it again.
	if published == nil || (ctx.Session.Stream() != nil && ctx.Session.Stream() != published.stream) {
		return &base.Response{StatusCode: base.StatusNotFound}, nil, nil
	}
	return &base.Response{StatusCode: base.StatusOK}, published.stream, nil
}

func (server *RTSPServer) OnPlay(ctx *gortsplib.ServerHandlerOnPlayCtx) (*base.Response, error) {
	published := server.path(ctx.Session.Path())
	if published != nil && published.backchannel != nil && ctx.Session.Stream() == published.stream {
		speaker, backchannel := ctx.Session, published.backchannel
		ctx.Session.OnPacketRTPAny(func(media *description.Media, _ format.Format, packet *rtp.Packet) {
			if media.IsBackChannel {
				backchannel(speaker, packet)
			}
		})
	}
	return &base.Response{StatusCode: base.StatusOK}, nil
}

// The library logs these with the standard logger unless they are handled.
func (server *RTSPServer) OnStreamWriteError(ctx *gortsplib.ServerHandlerOnStreamWriteErrorCtx) {
	slog.Debug("RTSP reader is too slow", "error", ctx.Error)
}

func (server *RTSPServer) OnPacketsLost(ctx *gortsplib.ServerHandlerOnPacketsLostCtx) {
	slog.Debug("RTSP backchannel packets lost", "count", ctx.Lost)
}

func (server *RTSPServer) OnDecodeError(ctx *gortsplib.ServerHandlerOnDecodeErrorCtx) {
	slog.Debug("RTSP backchannel decode error", "error", ctx.Error)
}
