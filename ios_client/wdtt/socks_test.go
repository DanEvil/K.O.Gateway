package wdtt

import (
	"context"
	"encoding/binary"
	"io"
	"net"
	"testing"
	"time"
)

type loopDialer struct{}

func (loopDialer) DialContext(_ context.Context, network, address string) (net.Conn, error) {
	return net.Dial(network, address)
}

func TestSocksConnect(t *testing.T) {
	echo, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer echo.Close()
	go func() {
		for {
			c, err := echo.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				_, _ = io.Copy(c, c)
			}()
		}
	}()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	srv := newSocksServer("127.0.0.1:0", loopDialer{})
	if err := srv.start(ctx); err != nil {
		t.Fatal(err)
	}
	defer srv.stop()
	proxy := srv.ln.Addr().String()

	conn, err := net.Dial("tcp", proxy)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(5 * time.Second))

	if _, err := conn.Write([]byte{5, 1, 0}); err != nil {
		t.Fatal(err)
	}
	reply := make([]byte, 2)
	if _, err := io.ReadFull(conn, reply); err != nil {
		t.Fatal(err)
	}
	if reply[0] != 5 || reply[1] != 0 {
		t.Fatalf("greeting reply %v", reply)
	}

	req := []byte{5, cmdConnect, 0, 3, byte(len("127.0.0.1"))}
	req = append(req, "127.0.0.1"...)
	port := make([]byte, 2)
	binary.BigEndian.PutUint16(port, uint16(echo.Addr().(*net.TCPAddr).Port))
	req = append(req, port...)
	if _, err := conn.Write(req); err != nil {
		t.Fatal(err)
	}
	resp := make([]byte, 10)
	if _, err := io.ReadFull(conn, resp); err != nil {
		t.Fatal(err)
	}
	if resp[1] != 0 {
		t.Fatalf("connect reply %v", resp)
	}

	if _, err := conn.Write([]byte("ping")); err != nil {
		t.Fatal(err)
	}
	got := make([]byte, 4)
	if _, err := io.ReadFull(conn, got); err != nil {
		t.Fatal(err)
	}
	if string(got) != "ping" {
		t.Fatalf("echo %q", got)
	}
}

func TestSocksUDPAssociate(t *testing.T) {
	udpEcho, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer udpEcho.Close()
	go func() {
		buf := make([]byte, 2048)
		for {
			n, from, err := udpEcho.ReadFromUDP(buf)
			if err != nil {
				return
			}
			_, _ = udpEcho.WriteToUDP(buf[:n], from)
		}
	}()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	srv := newSocksServer("127.0.0.1:0", loopDialer{})
	if err := srv.start(ctx); err != nil {
		t.Fatal(err)
	}
	defer srv.stop()
	proxy := srv.ln.Addr().String()

	conn, err := net.Dial("tcp", proxy)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
	if _, err := conn.Write([]byte{5, 1, 0}); err != nil {
		t.Fatal(err)
	}
	greet := make([]byte, 2)
	if _, err := io.ReadFull(conn, greet); err != nil {
		t.Fatal(err)
	}
	req := []byte{5, cmdUDPAssoc, 0, 1, 0, 0, 0, 0, 0, 0}
	if _, err := conn.Write(req); err != nil {
		t.Fatal(err)
	}
	resp := make([]byte, 10)
	if _, err := io.ReadFull(conn, resp); err != nil {
		t.Fatal(err)
	}
	if resp[1] != 0 {
		t.Fatalf("associate reply %v", resp)
	}
	relay := &net.UDPAddr{
		IP:   net.IPv4(127, 0, 0, 1),
		Port: int(binary.BigEndian.Uint16(resp[8:10])),
	}
	if relay.Port == 0 {
		relay = &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: portOf(proxy)}
	}

	client, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	_ = client.SetDeadline(time.Now().Add(5 * time.Second))

	frame := []byte{0, 0, 0, 1, 127, 0, 0, 1}
	p := make([]byte, 2)
	binary.BigEndian.PutUint16(p, uint16(udpEcho.LocalAddr().(*net.UDPAddr).Port))
	frame = append(frame, p...)
	frame = append(frame, []byte("pong")...)
	if _, err := client.WriteToUDP(frame, relay); err != nil {
		t.Fatal(err)
	}

	buf := make([]byte, 2048)
	n, _, err := client.ReadFromUDP(buf)
	if err != nil {
		t.Fatalf("udp reply: %v", err)
	}
	if n < 4+4+2+4 {
		t.Fatalf("short reply %d", n)
	}
	payload := buf[n-4 : n]
	if string(payload) != "pong" {
		t.Fatalf("payload %q (frame %v)", payload, buf[:n-4])
	}
}
