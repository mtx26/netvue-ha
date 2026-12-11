FROM golang:1.26.12-bookworm@sha256:3b99e9aac875be108f84977411858dff8155b1ee26f154a4c025139f7b3353ff AS build

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
# The CI passes the commit; GET /api/v1/status reports it.
ARG VERSION=dev
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
    go build -trimpath -buildvcs=false \
    -ldflags="-s -w -X github.com/mtx26/netvue-ha/internal/manager.Version=${VERSION}" \
    -o /out/netvue-bridge ./cmd/netvue-bridge

# Minimal static LGPL FFmpeg: only the raw PCM -> AAC-LC/ADTS encode of the
# microphone (internal/manager/opus_aac.go); Opus is decoded in Go. Debian's
# full ffmpeg package made up most of the image.
FROM golang:1.26.12-bookworm@sha256:3b99e9aac875be108f84977411858dff8155b1ee26f154a4c025139f7b3353ff AS ffmpeg
WORKDIR /ffmpeg
RUN curl -fsSLo ffmpeg.tar.gz https://ffmpeg.org/releases/ffmpeg-8.1.4.tar.gz \
    && echo 'ee4c6b542568921eb9bc2e9bdecb269df45223ed73e407bf8123dd0121aa5e9d  ffmpeg.tar.gz' | sha256sum -c - \
    && tar -xzf ffmpeg.tar.gz --strip-components=1 \
    && ./configure --disable-everything --disable-autodetect --disable-doc \
      --disable-ffplay --disable-ffprobe --disable-network --disable-x86asm \
      --enable-protocol=pipe --enable-demuxer=pcm_s16le --enable-decoder=pcm_s16le \
      --enable-encoder=aac --enable-muxer=adts --enable-filter=aresample \
      --extra-ldflags=-static \
    && make -j"$(nproc)" ffmpeg

FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
RUN rm -f /etc/apt/sources.list.d/debian.sources \
    && printf '%s\n' \
      'deb http://snapshot.debian.org/archive/debian/20261105T000000Z bookworm main' \
      'deb http://snapshot.debian.org/archive/debian-security/20261105T000000Z bookworm-security main' \
      > /etc/apt/sources.list \
    && apt-get -o Acquire::Check-Valid-Until=false update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 10001 -g 10001 /data
COPY --from=ffmpeg /ffmpeg/ffmpeg /usr/local/bin/ffmpeg
COPY --from=build /out/netvue-bridge /netvue-bridge
LABEL org.opencontainers.image.source="https://github.com/mtx26/netvue-ha"
USER 10001:10001
# A new volume on /data takes this owner: the saved cameras (NETVUE_CAMERAS_FILE).
VOLUME /data
# start-period covers the 30 s wait for the RTSP port during a stack update.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD ["/netvue-bridge", "healthcheck"]
STOPSIGNAL SIGTERM
ENTRYPOINT ["/netvue-bridge"]
