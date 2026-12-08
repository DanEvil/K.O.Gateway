package wdtt

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

const (
	socksVersion = 5
	cmdConnect   = 1
	cmdUDPAssoc  = 3

	assocIdleTimeout = 90 * time.Second
	maxAssociations  = 32
	maxUDPFlows      = 256
)

// socksServer answers SOCKS5 CONNECT and UDP ASSOCIATE on a loopback address.
//
// Libbox connects the profile's `1-wdtt` outbound here. TCP flows are dialed
// through the netstack, so they leave the phone as WDTT raw packets.
type socksServer struct {
	addr string
	dial dialer

	ln net.Listener

	mu    sync.Mutex
	conns map[net.Conn]struct{}
	udp   map[*udpRelay]struct{}
}

func newSocksServer(addr string, d dialer) *socksServer {
	return &socksServer{
		addr:  addr,
		dial:  d,
		conns: map[net.Conn]struct{}{},
		udp:   map[*udpRelay]struct{}{},
	}
}

func (s *socksServer) start(ctx context.Context) error {
	ln, err := net.Listen("tcp", s.addr)
	if err != nil {
		return err
	}
	s.ln = ln
	go func() {
		<-ctx.Done()
		_ = ln.Close()
		s.mu.Lock()
		for c := range s.conns {
			_ = c.Close()
		}
		for r := range s.udp {
			r.close()
		}
		s.mu.Unlock()
	}()
	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			s.mu.Lock()
			s.conns[conn] = struct{}{}
			s.mu.Unlock()
			go s.handle(ctx, conn)
		}
	}()
	return nil
}

func (s *socksServer) stop() {
	if s.ln != nil {
		_ = s.ln.Close()
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	for c := range s.conns {
		_ = c.Close()
	}
	for r := range s.udp {
		r.close()
	}
}

func (s *socksServer) forget(c net.Conn) {
	s.mu.Lock()
	delete(s.conns, c)
	s.mu.Unlock()
	_ = c.Close()
}

func (s *socksServer) handle(ctx context.Context, conn net.Conn) {
	defer s.forget(conn)
	_ = conn.SetDeadline(time.Now().Add(2 * time.Minute))

	buf := make([]byte, 512)
	if _, err := io.ReadFull(conn, buf[:2]); err != nil {
		return
	}
	if buf[0] != socksVersion {
		return
	}
	methods := int(buf[1])
	if methods == 0 || methods > 16 {
		return
	}
	if _, err := io.ReadFull(conn, buf[:methods]); err != nil {
		return
	}
	noAuth := false
	for i := 0; i < methods; i++ {
		if buf[i] == 0 {
			noAuth = true
			break
		}
	}
	if !noAuth {
		_, _ = conn.Write([]byte{socksVersion, 0xFF})
		return
	}
	if _, err := conn.Write([]byte{socksVersion, 0}); err != nil {
		return
	}

	if _, err := io.ReadFull(conn, buf[:4]); err != nil {
		return
	}
	if buf[0] != socksVersion {
		return
	}
	cmd := buf[1]
	target, err := readSocksAddr(conn, buf[3])
	if err != nil {
		writeSocksReply(conn, 0x08)
		return
	}

	switch cmd {
	case cmdConnect:
		s.handleConnect(ctx, conn, target)
	case cmdUDPAssoc:
		s.handleAssociate(ctx, conn)
	default:
		writeSocksReply(conn, 0x07)
	}
}

func (s *socksServer) handleConnect(ctx context.Context, conn net.Conn, target string) {
	dctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	upstream, err := s.dial.DialContext(dctx, "tcp", target)
	if err != nil {
		log.Printf("[WDTT][SOCKS] connect %s: %v", target, err)
		writeSocksReply(conn, 0x05)
		return
	}
	defer upstream.Close()
	_ = conn.SetDeadline(time.Time{})
	writeSocksReply(conn, 0x00)

	done := make(chan struct{}, 2)
	go func() {
		_, _ = io.Copy(upstream, conn)
		if tcp, ok := upstream.(*net.TCPConn); ok {
			_ = tcp.CloseWrite()
		}
		done <- struct{}{}
	}()
	go func() {
		_, _ = io.Copy(conn, upstream)
		if tcp, ok := conn.(*net.TCPConn); ok {
			_ = tcp.CloseWrite()
		}
		done <- struct{}{}
	}()
	<-done
	select {
	case <-done:
	case <-time.After(2 * time.Second):
	}
}

func (s *socksServer) handleAssociate(ctx context.Context, conn net.Conn) {
	s.mu.Lock()
	if len(s.udp) >= maxAssociations {
		s.mu.Unlock()
		writeSocksReply(conn, 0x07)
		return
	}
	relay, err := newUDPRelay(ctx, s.addr, s.dial)
	if err != nil {
		s.mu.Unlock()
		log.Printf("[WDTT][SOCKS] udp associate: %v", err)
		writeSocksReply(conn, 0x01)
		return
	}
	s.udp[relay] = struct{}{}
	s.mu.Unlock()

	defer func() {
		s.mu.Lock()
		delete(s.udp, relay)
		s.mu.Unlock()
		relay.close()
	}()

	_ = conn.SetDeadline(time.Time{})
	bnd := relay.localAddr()
	reply := []byte{5, 0, 0, 1, 0, 0, 0, 0, 0, 0}
	if ip := bnd.IP.To4(); ip != nil {
		copy(reply[4:8], ip)
		binary.BigEndian.PutUint16(reply[8:10], uint16(bnd.Port))
	}
	if _, err := conn.Write(reply); err != nil {
		return
	}
	// RFC 1928: the TCP control connection stays open for the association.
	_, _ = io.Copy(io.Discard, conn)
}

func readSocksAddr(r io.Reader, atyp byte) (string, error) {
	buf := make([]byte, 260)
	var host string
	switch atyp {
	case 1:
		if _, err := io.ReadFull(r, buf[:4]); err != nil {
			return "", err
		}
		host = net.IP(buf[:4]).String()
	case 3:
		if _, err := io.ReadFull(r, buf[:1]); err != nil {
			return "", err
		}
		l := int(buf[0])
		if l == 0 {
			return "", errors.New("empty domain")
		}
		if _, err := io.ReadFull(r, buf[:l]); err != nil {
			return "", err
		}
		host = string(buf[:l])
	case 4:
		if _, err := io.ReadFull(r, buf[:16]); err != nil {
			return "", err
		}
		host = net.IP(buf[:16]).String()
	default:
		return "", fmt.Errorf("bad atyp %d", atyp)
	}
	if _, err := io.ReadFull(r, buf[:2]); err != nil {
		return "", err
	}
	port := binary.BigEndian.Uint16(buf[:2])
	return net.JoinHostPort(host, strconv.Itoa(int(port))), nil
}

func writeSocksReply(w io.Writer, code byte) {
	_, _ = w.Write([]byte{5, code, 0, 1, 0, 0, 0, 0, 0, 0})
}

// ---------- UDP ASSOCIATE ----------

type udpFlow struct {
	conn   net.Conn
	target string
	last   atomic.Int64
}

type udpRelay struct {
	ctx    context.Context
	cancel context.CancelFunc
	sock   *net.UDPConn
	dial   dialer

	mu     sync.Mutex
	client *net.UDPAddr
	flows  map[string]*udpFlow
}

func newUDPRelay(parent context.Context, socksAddr string, d dialer) (*udpRelay, error) {
	host, _, err := net.SplitHostPort(socksAddr)
	if err != nil || host == "" || host == "0.0.0.0" || host == "::" {
		host = "127.0.0.1"
	}
	port := portOf(socksAddr)
	// Bind UDP on the same host:port as the TCP listener: some SOCKS clients
	// (including Libbox) send datagrams to the configured server address and
	// ignore BND.ADDR. If the port is busy, fall back to an ephemeral port.
	udpAddr := &net.UDPAddr{IP: net.ParseIP(host), Port: port}
	conn, err := net.ListenUDP("udp", udpAddr)
	if err != nil {
		conn, err = net.ListenUDP("udp", &net.UDPAddr{IP: net.ParseIP(host)})
		if err != nil {
			return nil, err
		}
	}
	ctx, cancel := context.WithCancel(parent)
	r := &udpRelay{ctx: ctx, cancel: cancel, sock: conn, dial: d, flows: map[string]*udpFlow{}}
	go r.readLoop()
	go r.reapLoop()
	return r, nil
}

func (r *udpRelay) localAddr() *net.UDPAddr {
	if addr, ok := r.sock.LocalAddr().(*net.UDPAddr); ok {
		return addr
	}
	return &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)}
}

func (r *udpRelay) close() {
	r.cancel()
	_ = r.sock.Close()
	r.mu.Lock()
	for _, f := range r.flows {
		_ = f.conn.Close()
	}
	r.flows = map[string]*udpFlow{}
	r.mu.Unlock()
}

func (r *udpRelay) readLoop() {
	buf := make([]byte, 65535)
	for {
		n, from, err := r.sock.ReadFromUDP(buf)
		if err != nil {
			return
		}
		if n < 10 || buf[0] != 0 || buf[1] != 0 {
			continue
		}
		if buf[2] != 0 { // fragmented UDP is not supported
			continue
		}
		r.mu.Lock()
		if r.client == nil {
			r.client = from
		}
		client := r.client
		r.mu.Unlock()
		if from.Port != client.Port || !from.IP.Equal(client.IP) {
			continue
		}
		reader := &sliceReader{data: buf[3:n]}
		var atyp [1]byte
		if _, err := io.ReadFull(reader, atyp[:]); err != nil {
			continue
		}
		target, err := readSocksAddr(reader, atyp[0])
		if err != nil {
			continue
		}
		payload := reader.rest()
		if len(payload) == 0 {
			continue
		}
		flow := r.flowFor(target)
		if flow == nil {
			continue
		}
		flow.last.Store(time.Now().UnixNano())
		_, _ = flow.conn.Write(payload)
	}
}

func (r *udpRelay) flowFor(target string) *udpFlow {
	r.mu.Lock()
	if f, ok := r.flows[target]; ok {
		r.mu.Unlock()
		return f
	}
	if len(r.flows) >= maxUDPFlows {
		r.mu.Unlock()
		return nil
	}
	r.mu.Unlock()

	dctx, cancel := context.WithTimeout(r.ctx, 30*time.Second)
	conn, err := r.dial.DialContext(dctx, "udp", target)
	cancel()
	if err != nil {
		log.Printf("[WDTT][SOCKS] udp %s: %v", target, err)
		return nil
	}
	f := &udpFlow{conn: conn, target: target}
	f.last.Store(time.Now().UnixNano())

	r.mu.Lock()
	r.flows[target] = f
	r.mu.Unlock()
	go r.pump(f)
	return f
}

func (r *udpRelay) pump(f *udpFlow) {
	buf := make([]byte, 65535)
	for {
		_ = f.conn.SetReadDeadline(time.Now().Add(assocIdleTimeout))
		n, err := f.conn.Read(buf)
		if err != nil {
			r.drop(f)
			return
		}
		r.mu.Lock()
		client := r.client
		r.mu.Unlock()
		if client == nil {
			continue
		}
		frame := encodeUDPFrame(f.target, buf[:n])
		if _, err := r.sock.WriteToUDP(frame, client); err != nil {
			return
		}
	}
}

func (r *udpRelay) drop(f *udpFlow) {
	r.mu.Lock()
	if cur, ok := r.flows[f.target]; ok && cur == f {
		delete(r.flows, f.target)
	}
	r.mu.Unlock()
	_ = f.conn.Close()
}

func (r *udpRelay) reapLoop() {
	t := time.NewTicker(30 * time.Second)
	defer t.Stop()
	for {
		select {
		case <-r.ctx.Done():
			return
		case <-t.C:
		}
		cutoff := time.Now().Add(-assocIdleTimeout).UnixNano()
		r.mu.Lock()
		stale := make([]*udpFlow, 0, len(r.flows))
		for _, f := range r.flows {
			if f.last.Load() < cutoff {
				stale = append(stale, f)
			}
		}
		r.mu.Unlock()
		for _, f := range stale {
			r.drop(f)
		}
	}
}

func encodeUDPFrame(target string, payload []byte) []byte {
	host, portStr, err := net.SplitHostPort(target)
	if err != nil {
		host = target
		portStr = "0"
	}
	port, _ := strconv.Atoi(portStr)
	frame := make([]byte, 0, 4+len(host)+2+len(payload))
	frame = append(frame, 0, 0, 0)
	if ip := net.ParseIP(host); ip != nil && ip.To4() != nil {
		frame = append(frame, 1)
		frame = append(frame, ip.To4()...)
	} else if ip != nil {
		frame = append(frame, 4)
		frame = append(frame, ip.To16()...)
	} else {
		frame = append(frame, 3, byte(len(host)))
		frame = append(frame, host...)
	}
	var pb [2]byte
	binary.BigEndian.PutUint16(pb[:], uint16(port))
	frame = append(frame, pb[:]...)
	frame = append(frame, payload...)
	return frame
}

// sliceReader is a tiny io.Reader over a byte slice that keeps the tail.
type sliceReader struct {
	data []byte
	off  int
}

func (s *sliceReader) Read(p []byte) (int, error) {
	if s.off >= len(s.data) {
		return 0, io.EOF
	}
	n := copy(p, s.data[s.off:])
	s.off += n
	return n, nil
}

func (s *sliceReader) rest() []byte {
	if s.off >= len(s.data) {
		return nil
	}
	return s.data[s.off:]
}
