package wdtt

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net"
	"net/netip"
	"sync"
	"sync/atomic"
	"time"

	"golang.zx2c4.com/wireguard/tun/netstack"
	"wg-turn-client/core"
)

const (
	// CoreListen is the loopback UDP port the WDTT engine bridges packets on.
	CoreListen = "127.0.0.1:19000"
	// DefaultSocksAddr matches the `socks` outbound the backend puts in the
	// iOS sing-box profile ("1-wdtt" -> 127.0.0.1:19001).
	DefaultSocksAddr = "127.0.0.1:19001"

	// connectTimeout caps the wait for the TUN address and the first
	// raw_config. A healthy bootstrap takes 2–5 s; anything past half a
	// minute is a dead VK relay and only delays the error the user needs
	// to see, so the ceiling is deliberately short.
	connectTimeout = 25 * time.Second

	// defaultObfsMode masks WDTT as a video call (RTP PT 96); the server
	// accepts both video and audio payload types.
	defaultObfsMode = "video"
	// defaultWorkers is one TURN group; more workers add parallel sessions.
	defaultWorkers = 9
)

type dialer interface {
	DialContext(ctx context.Context, network, address string) (net.Conn, error)
}

type runtimeState struct {
	mu        sync.Mutex
	cancel    context.CancelFunc
	done      chan struct{}
	link      string
	socks     string
	ip        string
	state     atomic.Value // string
	lastErr   atomic.Value // string
	upBytes   atomic.Uint64
	downBytes atomic.Uint64
	since     time.Time
}

var engine runtimeState

func init() {
	engine.state.Store("stopped")
	engine.lastErr.Store("")
}

// Start launches the WDTT engine and blocks until the TUN address is known and
// the SOCKS5 endpoint is listening. Returns false on failure; LastError() has
// the reason. gomobile-friendly: no NSError bridging.
//
// link       — panel `wdtt://` string (colon or base64 JSON form)
// socksAddr  — loopback listen address, e.g. "127.0.0.1:19001"
// configRoot — writable app-container directory for engine config
//
// gomobile exports this to Swift; call it off the main thread.
func Start(link, socksAddr, configRoot string) bool {
	engine.mu.Lock()
	stopLocked()
	if socksAddr == "" {
		socksAddr = DefaultSocksAddr
	}
	li, err := parseLink(link)
	if err != nil {
		engine.mu.Unlock()
		engine.lastErr.Store(err.Error())
		engine.state.Store("error")
		return false
	}
	if len(li.Hashes) == 0 {
		engine.mu.Unlock()
		err := errors.New("wdtt: link has no vk hashes")
		engine.lastErr.Store(err.Error())
		engine.state.Store("error")
		return false
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	engine.cancel = cancel
	engine.done = done
	engine.link = link
	engine.socks = socksAddr
	engine.ip = ""
	engine.since = time.Now()
	engine.upBytes.Store(0)
	engine.downBytes.Store(0)
	engine.lastErr.Store("")
	engine.state.Store("starting")
	engine.mu.Unlock()

	if configRoot != "" {
		core.SetConfigRoot(configRoot)
	}

	ready := make(chan error, 1)
	go func() {
		defer close(done)
		err := serve(ctx, li, socksAddr, ready)
		if err != nil {
			engine.lastErr.Store(err.Error())
			engine.state.Store("error")
			log.Printf("[WDTT] stopped: %v", err)
			return
		}
		engine.state.Store("stopped")
	}()

	select {
	case err := <-ready:
		if err != nil {
			Stop()
			return false
		}
		// A concurrent Stop may have cancelled startup between ready and here.
		if ctx.Err() != nil {
			return false
		}
		engine.state.Store("running")
		return true
	case <-done:
		// serve returned before signalling ready; lastErr is authoritative.
		return false
	case <-time.After(connectTimeout):
		Stop()
		engine.lastErr.Store("wdtt: startup timeout (25s)")
		engine.state.Store("error")
		return false
	}
}

// Stop tears the engine down. Safe to call repeatedly and before Start.
func Stop() {
	engine.mu.Lock()
	defer engine.mu.Unlock()
	stopLocked()
}

func stopLocked() {
	if engine.cancel != nil {
		engine.cancel()
		engine.cancel = nil
	}
	if engine.done != nil {
		select {
		case <-engine.done:
		case <-time.After(10 * time.Second):
			log.Printf("[WDTT] stop timeout")
		}
		engine.done = nil
	}
	engine.state.Store("stopped")
}

// Status returns a JSON object for the Swift settings screen.
func Status() string {
	state, _ := engine.state.Load().(string)
	lastErr, _ := engine.lastErr.Load().(string)
	engine.mu.Lock()
	link := engine.link
	socks := engine.socks
	ip := engine.ip
	since := engine.since
	engine.mu.Unlock()
	payload := map[string]any{
		"state":      state,
		"link_host":  linkHost(link),
		"socks":      socks,
		"ip":         ip,
		"up_bytes":   engine.upBytes.Load(),
		"down_bytes": engine.downBytes.Load(),
		"since":      since.Unix(),
		"last_error": lastErr,
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return `{"state":"error"}`
	}
	return string(raw)
}

// LastError is the reason Start returned false ("" when healthy).
func LastError() string {
	msg, _ := engine.lastErr.Load().(string)
	return msg
}

// Version is stamped into the iOS diagnostics screen.
func Version() string { return "1.0.0" }

func linkHost(link string) string {
	li, err := parseLink(link)
	if err != nil {
		return ""
	}
	return li.IP
}

func serve(ctx context.Context, li linkInfo, socksAddr string, ready chan<- error) error {
	peer := net.JoinHostPort(li.IP, li.DtlsPort)
	obfs := li.Obfs
	if obfs == "" {
		obfs = defaultObfsMode
	}
	workers := li.Workers
	if workers <= 0 {
		workers = defaultWorkers
	}
	cfg := core.Config{
		PeerAddr:      peer,
		Password:      li.Password,
		Hashes:        li.Hashes,
		Listen:        CoreListen,
		DeviceID:      "kogateway-ios",
		Workers:       workers,
		MTU:           1280,
		ObfsMode:      obfs,
		TunnelMode:    "raw",
		TurnTransport: "tcp",
		RawDirectPort: 0,
	}
	c := core.New(cfg)
	events, err := c.Start()
	if err != nil {
		return fmt.Errorf("core start: %w", err)
	}
	defer c.Stop()

	rawConf := make(chan string, 1)
	go func() {
		for ev := range events {
			switch ev.Type {
			case core.EventError:
				log.Printf("[WDTT][ERR] %s", ev.Message)
			case core.EventEvent:
				if ev.Name == "raw_config" {
					select {
					case rawConf <- ev.Data:
					default:
					}
				}
			case core.EventState:
				log.Printf("[WDTT][STATE] %s", ev.Status)
			}
		}
	}()

	var conf string
	select {
	case conf = <-rawConf:
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(connectTimeout):
		return errors.New("timeout waiting raw_config")
	}
	ip, mtu := parseRawConf(conf)
	addr, err := netip.ParseAddr(ip)
	if err != nil {
		return fmt.Errorf("raw_config IP %q: %w", ip, err)
	}
	if mtu < 1280 {
		mtu = 1280
	}
	engine.mu.Lock()
	engine.ip = addr.String()
	engine.mu.Unlock()

	dns := []netip.Addr{netip.MustParseAddr("1.1.1.1"), netip.MustParseAddr("8.8.8.8")}
	dev, ns, err := netstack.CreateNetTUN([]netip.Addr{addr}, dns, mtu)
	if err != nil {
		return fmt.Errorf("netstack: %w", err)
	}
	defer dev.Close()

	stopBridge := startBridge(ctx, dev, CoreListen)
	defer stopBridge()
	c.NotifyTunReady()

	srv := newSocksServer(socksAddr, ns)
	if err := srv.start(ctx); err != nil {
		return fmt.Errorf("socks: %w", err)
	}
	defer srv.stop()
	ready <- nil

	<-ctx.Done()
	return nil
}

// startBridge moves raw IPv4 packets between the userspace netstack and the
// engine's loopback UDP socket. Same shape as wdtt-socks/main.go, but no TUN
// fd and no netns: netstack is the packet device.
func startBridge(ctx context.Context, dev interface {
	Read(bufs [][]byte, sizes []int, offset int) (int, error)
	Write(bufs [][]byte, offset int) (int, error)
}, listen string) func() {
	uc, err := net.DialUDP("udp", nil, &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: portOf(listen)})
	if err != nil {
		log.Printf("[WDTT][BRIDGE] dial: %v", err)
		return func() {}
	}
	stop := make(chan struct{})
	go func() {
		bufs := [][]byte{make([]byte, 4096)}
		sizes := make([]int, 1)
		for {
			select {
			case <-ctx.Done():
				return
			case <-stop:
				return
			default:
			}
			n, err := dev.Read(bufs, sizes, 0)
			if err != nil {
				select {
				case <-ctx.Done():
					return
				case <-stop:
					return
				default:
					time.Sleep(20 * time.Millisecond)
					continue
				}
			}
			for i := 0; i < n; i++ {
				sz := sizes[i]
				if sz < 20 {
					continue
				}
				pkt := bufs[i][:sz]
				if pkt[0]>>4 != 4 {
					continue
				}
				if _, werr := uc.Write(pkt); werr == nil {
					engine.upBytes.Add(uint64(sz))
				}
			}
		}
	}()
	go func() {
		buf := make([]byte, 4096)
		for {
			_ = uc.SetReadDeadline(time.Now().Add(2 * time.Second))
			nr, err := uc.Read(buf)
			if err != nil {
				select {
				case <-ctx.Done():
					return
				case <-stop:
					return
				default:
					continue
				}
			}
			if nr < 20 || buf[0]>>4 != 4 {
				continue
			}
			pkt := buf[:nr]
			if _, werr := dev.Write([][]byte{pkt}, 0); werr == nil {
				engine.downBytes.Add(uint64(nr))
			}
		}
	}()
	return func() {
		close(stop)
		_ = uc.Close()
	}
}

func portOf(hostport string) int {
	_, p, err := net.SplitHostPort(hostport)
	if err != nil {
		return 19000
	}
	n := 0
	for _, c := range p {
		if c < '0' || c > '9' {
			return 19000
		}
		n = n*10 + int(c-'0')
	}
	if n == 0 || n > 65535 {
		return 19000
	}
	return n
}
