import Foundation
import Network
import Libbox
import NetworkExtension

/// Мост между sing-box (Libbox 1.12.x) и NetworkExtension:
/// маршруты, DNS, MTU, мониторинг интерфейсов и файловый дескриптор TUN.
final class TunnelPlatformInterface: NSObject, LibboxPlatformInterfaceProtocol {
    private let provider: PacketTunnelProvider
    private var networkSettings: NEPacketTunnelNetworkSettings?
    private var pathMonitor: Network.NWPathMonitor?

    init(provider: PacketTunnelProvider) {
        self.provider = provider
    }

    // MARK: - TUN

    func openTun(_ options: LibboxTunOptionsProtocol?, ret0_: UnsafeMutablePointer<Int32>?) throws {
        try runBlocking { [self] in
            try await openTun0(options, ret0_)
        }
    }

    private func openTun0(_ options: LibboxTunOptionsProtocol?, _ ret0_: UnsafeMutablePointer<Int32>?) async throws {
        guard let options else {
            throw TunnelError.message("Libbox передал пустые TUN-опции")
        }
        guard let ret0_ else {
            throw TunnelError.message("Libbox передал пустой указатель на fd")
        }

        let settings = NEPacketTunnelNetworkSettings(tunnelRemoteAddress: "127.0.0.1")
        if options.getAutoRoute() {
            let mtu = options.getMTU()
            settings.mtu = NSNumber(value: mtu > 0 ? mtu : 1320)

            let dnsServer = try options.getDNSServerAddress()
            let dnsSettings = NEDNSSettings(servers: [dnsServer.value])
            dnsSettings.matchDomains = [""]
            dnsSettings.matchDomainsNoSearch = true
            settings.dnsSettings = dnsSettings

            var ipv4Addresses: [String] = []
            var ipv4Masks: [String] = []
            let ipv4AddressIterator = options.getInet4Address()!
            while ipv4AddressIterator.hasNext() {
                let prefix = ipv4AddressIterator.next()!
                ipv4Addresses.append(prefix.address())
                ipv4Masks.append(prefix.mask())
            }
            let ipv4Settings = NEIPv4Settings(addresses: ipv4Addresses, subnetMasks: ipv4Masks)

            var ipv4Routes: [NEIPv4Route] = []
            let inet4RouteIterator = options.getInet4RouteAddress()!
            while inet4RouteIterator.hasNext() {
                let prefix = inet4RouteIterator.next()!
                ipv4Routes.append(
                    NEIPv4Route(destinationAddress: prefix.address(), subnetMask: prefix.mask())
                )
            }
            if ipv4Routes.isEmpty {
                ipv4Routes.append(NEIPv4Route.default())
            }
            var ipv4ExcludeRoutes: [NEIPv4Route] = []
            let inet4ExcludeIterator = options.getInet4RouteExcludeAddress()!
            while inet4ExcludeIterator.hasNext() {
                let prefix = inet4ExcludeIterator.next()!
                ipv4ExcludeRoutes.append(
                    NEIPv4Route(destinationAddress: prefix.address(), subnetMask: prefix.mask())
                )
            }
            ipv4Settings.includedRoutes = ipv4Routes
            ipv4Settings.excludedRoutes = ipv4ExcludeRoutes
            settings.ipv4Settings = ipv4Settings

            var ipv6Addresses: [String] = []
            var ipv6Prefixes: [NSNumber] = []
            let ipv6AddressIterator = options.getInet6Address()!
            while ipv6AddressIterator.hasNext() {
                let prefix = ipv6AddressIterator.next()!
                ipv6Addresses.append(prefix.address())
                ipv6Prefixes.append(NSNumber(value: prefix.prefix()))
            }
            let ipv6Settings = NEIPv6Settings(addresses: ipv6Addresses, networkPrefixLengths: ipv6Prefixes)

            var ipv6Routes: [NEIPv6Route] = []
            let inet6RouteIterator = options.getInet6RouteAddress()!
            while inet6RouteIterator.hasNext() {
                let prefix = inet6RouteIterator.next()!
                ipv6Routes.append(
                    NEIPv6Route(
                        destinationAddress: prefix.address(),
                        networkPrefixLength: NSNumber(value: prefix.prefix())
                    )
                )
            }
            if ipv6Routes.isEmpty {
                ipv6Routes.append(NEIPv6Route.default())
            }
            var ipv6ExcludeRoutes: [NEIPv6Route] = []
            let inet6ExcludeIterator = options.getInet6RouteExcludeAddress()!
            while inet6ExcludeIterator.hasNext() {
                let prefix = inet6ExcludeIterator.next()!
                ipv6ExcludeRoutes.append(
                    NEIPv6Route(
                        destinationAddress: prefix.address(),
                        networkPrefixLength: NSNumber(value: prefix.prefix())
                    )
                )
            }
            ipv6Settings.includedRoutes = ipv6Routes
            ipv6Settings.excludedRoutes = ipv6ExcludeRoutes
            settings.ipv6Settings = ipv6Settings
        }

        if options.isHTTPProxyEnabled() {
            let proxySettings = NEProxySettings()
            let proxyServer = NEProxyServer(
                address: options.getHTTPProxyServer(),
                port: Int(options.getHTTPProxyServerPort())
            )
            proxySettings.httpServer = proxyServer
            proxySettings.httpsServer = proxyServer
            proxySettings.httpEnabled = true
            proxySettings.httpsEnabled = true
            var bypassDomains: [String] = []
            let bypassIterator = options.getHTTPProxyBypassDomain()!
            while bypassIterator.hasNext() {
                bypassDomains.append(bypassIterator.next())
            }
            if !bypassDomains.isEmpty {
                proxySettings.exceptionList = bypassDomains
            }
            var matchDomains: [String] = []
            let matchIterator = options.getHTTPProxyMatchDomain()!
            while matchIterator.hasNext() {
                matchDomains.append(matchIterator.next())
            }
            if !matchDomains.isEmpty {
                proxySettings.matchDomains = matchDomains
            }
            settings.proxySettings = proxySettings
        }

        networkSettings = settings
        try await provider.setTunnelNetworkSettings(settings)

        if let tunFd = provider.packetFlow.value(forKeyPath: "socket.fileDescriptor") as? Int32 {
            ret0_.pointee = tunFd
            return
        }
        let loopFd = LibboxGetTunnelFileDescriptor()
        guard loopFd != -1 else {
            throw TunnelError.message("Не удалось получить файловый дескриптор TUN")
        }
        ret0_.pointee = loopFd
    }

    // MARK: - LibboxPlatformInterfaceProtocol

    func usePlatformAutoDetectControl() -> Bool {
        false
    }

    func autoDetectControl(_: Int32) throws {}

    func findConnectionOwner(
        _: Int32,
        sourceAddress _: String?,
        sourcePort _: Int32,
        destinationAddress _: String?,
        destinationPort _: Int32,
        ret0_ _: UnsafeMutablePointer<Int32>?
    ) throws {
        throw TunnelError.message("Определение владельца соединения недоступно на iOS")
    }

    func packageName(byUid _: Int32, error _: NSErrorPointer) -> String {
        ""
    }

    func uid(byPackageName _: String?, ret0_ _: UnsafeMutablePointer<Int32>?) throws {
        throw TunnelError.message("Определение UID по пакету недоступно на iOS")
    }

    func useProcFS() -> Bool {
        false
    }

    func writeLog(_ message: String?) {
        guard let message else { return }
        provider.writeMessage(message)
    }

    func startDefaultInterfaceMonitor(_ listener: LibboxInterfaceUpdateListenerProtocol?) throws {
        guard let listener else { return }
        let monitor = Network.NWPathMonitor()
        pathMonitor = monitor
        let semaphore = DispatchSemaphore(value: 0)
        monitor.pathUpdateHandler = { [weak self] path in
            self?.updateDefaultInterface(listener, path)
            semaphore.signal()
            monitor.pathUpdateHandler = { [weak self] path in
                self?.updateDefaultInterface(listener, path)
            }
        }
        monitor.start(queue: DispatchQueue.global(qos: .utility))
        semaphore.wait()
    }

    private func updateDefaultInterface(
        _ listener: LibboxInterfaceUpdateListenerProtocol,
        _ path: Network.NWPath
    ) {
        guard path.status != .unsatisfied,
              let defaultInterface = path.availableInterfaces.first else {
            listener.updateDefaultInterface(
                "",
                interfaceIndex: -1,
                isExpensive: false,
                isConstrained: false
            )
            return
        }
        listener.updateDefaultInterface(
            defaultInterface.name,
            interfaceIndex: Int32(defaultInterface.index),
            isExpensive: path.isExpensive,
            isConstrained: path.isConstrained
        )
    }

    func closeDefaultInterfaceMonitor(_: LibboxInterfaceUpdateListenerProtocol?) throws {
        pathMonitor?.cancel()
        pathMonitor = nil
    }

    func getInterfaces() throws -> LibboxNetworkInterfaceIteratorProtocol {
        guard let monitor = pathMonitor else {
            throw TunnelError.message("Монитор интерфейсов ещё не запущен")
        }
        let path = monitor.currentPath
        guard path.status != .unsatisfied else {
            return NetworkInterfaceArray([])
        }
        var interfaces: [LibboxNetworkInterface] = []
        for item in path.availableInterfaces {
            let interface = LibboxNetworkInterface()
            interface.name = item.name
            interface.index = Int32(item.index)
            switch item.type {
            case .wifi:
                interface.type = LibboxInterfaceTypeWIFI
            case .cellular:
                interface.type = LibboxInterfaceTypeCellular
            case .wiredEthernet:
                interface.type = LibboxInterfaceTypeEthernet
            default:
                interface.type = LibboxInterfaceTypeOther
            }
            interfaces.append(interface)
        }
        return NetworkInterfaceArray(interfaces)
    }

    func underNetworkExtension() -> Bool {
        true
    }

    func includeAllNetworks() -> Bool {
        false
    }

    func readWIFIState() -> LibboxWIFIState? {
        nil
    }

    func systemCertificates() -> (any LibboxStringIteratorProtocol)? {
        nil
    }

    func clearDNSCache() {
        guard let settings = networkSettings else { return }
        provider.reasserting = true
        provider.setTunnelNetworkSettings(nil) { _ in }
        provider.setTunnelNetworkSettings(settings) { _ in }
        provider.reasserting = false
    }

    func send(_ notification: LibboxNotification?) throws {
        guard let notification else { return }
        provider.writeMessage("notification: \(notification.title) \(notification.body)")
    }

    func localDNSTransport() -> (any LibboxLocalDNSTransportProtocol)? {
        nil
    }

    func reset() {
        networkSettings = nil
        pathMonitor?.cancel()
        pathMonitor = nil
    }
}

private final class NetworkInterfaceArray: NSObject, LibboxNetworkInterfaceIteratorProtocol {
    private var iterator: IndexingIterator<[LibboxNetworkInterface]>
    private var nextValue: LibboxNetworkInterface?

    init(_ array: [LibboxNetworkInterface]) {
        iterator = array.makeIterator()
    }

    func hasNext() -> Bool {
        nextValue = iterator.next()
        return nextValue != nil
    }

    func next() -> LibboxNetworkInterface? {
        nextValue
    }
}
