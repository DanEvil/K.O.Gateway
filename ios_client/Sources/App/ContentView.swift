import SwiftUI
import UIKit

struct ContentView: View {
    @EnvironmentObject private var manager: SubscriptionManager
    @State private var showLinkSheet = false
    @State private var pulse = false

    var body: some View {
        ZStack {
            Color.rawlineBackground.ignoresSafeArea()
            ambientGlow

            ScrollView(showsIndicators: false) {
                VStack(spacing: 16) {
                    header
                    connectCard
                    HStack(spacing: 14) {
                        daysCard
                        trafficCard
                    }
                    routingCard
                    wdttCard
                    refreshCard
                    footer
                }
                .padding(.horizontal, 20)
                .padding(.top, 12)
                .padding(.bottom, 28)
            }
        }
        .preferredColorScheme(.dark)
        .sheet(isPresented: $showLinkSheet) {
            LinkSheet()
                .environmentObject(manager)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .alert(
            "Rawline",
            isPresented: Binding(
                get: { manager.errorMessage != nil },
                set: { if !$0 { manager.clearError() } }
            )
        ) {
            Button("Понятно", role: .cancel) { manager.clearError() }
        } message: {
            Text(manager.errorMessage ?? "")
        }
        .task {
            await manager.autoRefreshIfNeeded()
        }
        .onAppear {
            withAnimation(.easeOut(duration: 2.4).repeatForever(autoreverses: false)) {
                pulse = true
            }
        }
    }

    private var ambientGlow: some View {
        VStack {
            RadialGradient(
                colors: [Color.rawlineAccentDeep.opacity(0.35), .clear],
                center: .top,
                startRadius: 20,
                endRadius: 420
            )
            .frame(height: 460)
            Spacer()
        }
        .ignoresSafeArea()
        .allowsHitTesting(false)
    }

    private var header: some View {
        HStack(alignment: .center) {
            VStack(alignment: .leading, spacing: 4) {
                Text("RAWLINE")
                    .font(.system(size: 22, weight: .heavy, design: .rounded))
                    .tracking(3)
                    .foregroundStyle(.white)
                Text(manager.profileTitle.uppercased())
                    .font(.system(size: 10, weight: .semibold, design: .rounded))
                    .tracking(2)
                    .foregroundStyle(Color.rawlineTextMuted)
            }
            Spacer()
            StatusPill(phase: manager.phase)
        }
        .padding(.bottom, 4)
    }

    private var connectCard: some View {
        VStack(spacing: 14) {
            Button {
                Task { await manager.toggle() }
            } label: {
                ZStack {
                    if manager.phase != .connected {
                        Circle()
                            .stroke(Color.rawlineAccent.opacity(0.35), lineWidth: 1.5)
                            .frame(width: 206, height: 206)
                            .scaleEffect(pulse ? 1.28 : 0.82)
                            .opacity(pulse ? 0 : 0.9)
                        Circle()
                            .stroke(Color.rawlineAccent.opacity(0.2), lineWidth: 1)
                            .frame(width: 206, height: 206)
                            .scaleEffect(pulse ? 1.5 : 0.7)
                            .opacity(pulse ? 0 : 0.55)
                            .animation(
                                .easeOut(duration: 2.4).repeatForever(autoreverses: false).delay(0.7),
                                value: pulse
                            )
                    }

                    Circle()
                        .fill(buttonGradient)
                        .frame(width: 156, height: 156)
                        .shadow(color: glowColor.opacity(0.55), radius: 30, x: 0, y: 12)

                    if manager.isBusy {
                        ProgressView()
                            .progressViewStyle(.circular)
                            .tint(.white)
                            .scaleEffect(1.5)
                    } else {
                        Image(systemName: manager.isConnected ? "stop.fill" : "power")
                            .font(.system(size: 48, weight: .semibold))
                            .foregroundStyle(.white)
                    }
                }
                .frame(height: 236)
            }
            .buttonStyle(.plain)
            .disabled(manager.isBusy)

            VStack(spacing: 6) {
                Text(manager.phase.title)
                    .font(.system(size: 24, weight: .bold, design: .rounded))
                    .foregroundStyle(.white)
                Text(manager.statusText)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Color.rawlineTextMuted)
                    .multilineTextAlignment(.center)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 18)
        .bento(padding: 20)
    }

    private var daysCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("Осталось", systemImage: "calendar")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Color.rawlineTextMuted)
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(manager.daysLeft > 0 ? "\(manager.daysLeft)" : "—")
                    .font(.system(size: 40, weight: .heavy, design: .rounded))
                    .foregroundStyle(.white)
                if manager.daysLeft > 0 {
                    Text("дн.")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Color.rawlineTextMuted)
                }
            }
            Text(expiryText)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(Color.rawlineTextMuted)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .bento()
    }

    private var trafficCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("Трафик", systemImage: "arrow.up.arrow.down")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Color.rawlineTextMuted)
            Text(trafficHeadline)
                .font(.system(size: 24, weight: .heavy, design: .rounded))
                .foregroundStyle(.white)
                .lineLimit(1)
                .minimumScaleFactor(0.7)
            if manager.trafficTotalBytes > 0 {
                ProgressView(value: trafficProgress)
                    .tint(Color.rawlineMint)
                    .background(Color.rawlineStroke)
                    .clipShape(Capsule())
                Text(trafficCaption)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Color.rawlineTextMuted)
                    .lineLimit(1)
            } else {
                Text("Без ограничений")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Color.rawlineTextMuted)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .bento()
    }

    private var routingCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("Маршрутизация", systemImage: "arrow.left.arrow.right")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                Spacer()
                Text(manager.routingMode.shortTitle)
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(Color.rawlineAccent)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color.rawlineAccent.opacity(0.12))
                    .clipShape(Capsule())
            }
            Text(manager.routingMode.subtitle)
                .font(.system(size: 12))
                .foregroundStyle(Color.rawlineTextMuted)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 8) {
                ForEach(RoutingMode.allCases) { mode in
                    Button {
                        manager.setRoutingMode(mode)
                    } label: {
                        Text(mode.shortTitle)
                            .font(.system(size: 13, weight: .semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 10)
                            .background(
                                RoundedRectangle(cornerRadius: 14, style: .continuous)
                                    .fill(manager.routingMode == mode
                                          ? Color.rawlineAccent.opacity(0.18)
                                          : Color.rawlineCardSoft)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 14, style: .continuous)
                                    .stroke(manager.routingMode == mode
                                            ? Color.rawlineAccent.opacity(0.6)
                                            : Color.rawlineStroke,
                                            lineWidth: 1)
                            )
                            .foregroundStyle(manager.routingMode == mode ? Color.rawlineAccent : .white)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .bento()
    }

    private var wdttCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("WDTT (VK TURN)", systemImage: "antenna.radiowaves.left.and.right")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                Spacer()
                Toggle("", isOn: Binding(
                    get: { manager.wdttEnabled },
                    set: { manager.setWDTTEnabled($0) }
                ))
                .labelsHidden()
                .tint(Color.rawlineAccent)
                .disabled(manager.wdttLink.isEmpty)
            }
            Text(manager.wdttLink.isEmpty
                 ? "Ключ WDTT придёт вместе с подпиской. Обновите её, когда нода с WDTT будет активна."
                 : "Собственный протокол K.O. Gateway поверх VK TURN. Движок поднимается внутри туннеля, канал участвует в auto-select.")
                .font(.system(size: 12))
                .foregroundStyle(Color.rawlineTextMuted)
                .fixedSize(horizontal: false, vertical: true)
            Text("Happ и OpenFlux этот канал не понимают: WDTT работает только внутри K.O. Gateway для iOS.")
                .font(.system(size: 11))
                .foregroundStyle(Color.rawlineTextMuted.opacity(0.8))
                .fixedSize(horizontal: false, vertical: true)
        }
        .bento()
    }

    private var refreshCard: some View {
        Button {
            Task { await manager.refresh() }
        } label: {
            HStack(spacing: 12) {
                ZStack {
                    Circle()
                        .fill(Color.rawlineAccent.opacity(0.14))
                        .frame(width: 38, height: 38)
                    if manager.isRefreshing {
                        ProgressView().tint(Color.rawlineAccent)
                    } else {
                        Image(systemName: "arrow.triangle.2.circlepath")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(Color.rawlineAccent)
                    }
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("Обновить подписку")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(.white)
                    Text(refreshCaption)
                        .font(.system(size: 11))
                        .foregroundStyle(Color.rawlineTextMuted)
                }
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(Color.rawlineTextMuted)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(manager.isRefreshing)
        .bento()
    }

    private var footer: some View {
        VStack(spacing: 10) {
            Button {
                showLinkSheet = true
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "link")
                    Text(manager.hasSubscription ? "Изменить ссылку" : "Добавить ссылку подписки")
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Color.rawlineAccent)
            }
            .buttonStyle(.plain)

            Text("Rawline · sing-box · \(appVersion)")
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(Color.rawlineTextMuted.opacity(0.7))
        }
        .padding(.top, 6)
    }

    // MARK: - Derived

    private var buttonGradient: LinearGradient {
        if manager.isConnected {
            return LinearGradient(
                colors: [Color.rawlineMint, Color(hex: 0x0EA5E9)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
        }
        return LinearGradient(
            colors: [Color.rawlineAccent, Color.rawlineAccentDeep],
            startPoint: .topLeading,
            endPoint: .bottomTrailing
        )
    }

    private var glowColor: Color {
        manager.isConnected ? Color.rawlineMint : Color.rawlineAccentDeep
    }

    private var trafficProgress: Double {
        guard manager.trafficTotalBytes > 0 else { return 0 }
        let ratio = Double(manager.trafficUsedBytes) / Double(manager.trafficTotalBytes)
        return min(max(ratio, 0), 1)
    }

    private var trafficHeadline: String {
        guard manager.trafficUsedBytes > 0 else {
            return manager.trafficTotalBytes > 0 ? "0 ГБ" : "∞"
        }
        return Self.bytes(manager.trafficUsedBytes)
    }

    private var trafficCaption: String {
        "из \(Self.bytes(manager.trafficTotalBytes))"
    }

    private var expiryText: String {
        let timestamp = AppConfig.expireTimestamp
        guard timestamp > 0 else { return "нет данных" }
        let date = Date(timeIntervalSince1970: TimeInterval(timestamp))
        return "до \(Self.dateFormatter.string(from: date))"
    }

    private var refreshCaption: String {
        guard let last = manager.lastRefresh else { return "Конфиг ещё не загружался" }
        return "Обновлено \(Self.timeFormatter.string(from: last))"
    }

    private var appVersion: String {
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "1.0"
        let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "0"
        return "v\(version) (\(build))"
    }

    private static func bytes(_ value: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: value, countStyle: .binary)
    }

    private static let dateFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "ru_RU")
        formatter.dateFormat = "d MMM yyyy"
        return formatter
    }()

    private static let timeFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "ru_RU")
        formatter.dateFormat = "d MMM, HH:mm"
        return formatter
    }()
}

private struct StatusPill: View {
    let phase: SubscriptionManager.Phase

    var body: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(color)
                .frame(width: 7, height: 7)
            Text(phase.title)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(.white)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .background(Color.rawlineCard)
        .overlay(
            Capsule().stroke(Color.rawlineStroke, lineWidth: 1)
        )
        .clipShape(Capsule())
    }

    private var color: Color {
        switch phase {
        case .connected: return .rawlineMint
        case .connecting, .reasserting: return .rawlineAccent
        case .disconnecting: return .rawlineDanger
        case .disconnected: return .rawlineTextMuted
        }
    }
}

private struct LinkSheet: View {
    @EnvironmentObject private var manager: SubscriptionManager
    @Environment(\.dismiss) private var dismiss
    @State private var text = ""
    @State private var isSaving = false

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 16) {
                Text("Ссылка подписки")
                    .font(.system(size: 20, weight: .bold, design: .rounded))
                Text("Скопируйте адрес вида https://домен/s/токен в боте Rawline и вставьте его сюда. Ссылка обновляется автоматически.")
                    .font(.system(size: 13))
                    .foregroundStyle(Color.rawlineTextMuted)

                TextField("https://…/s/…", text: $text, axis: .vertical)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                    .font(.system(size: 14, design: .monospaced))
                    .padding(14)
                    .background(Color.rawlineCardSoft)
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .stroke(Color.rawlineStroke, lineWidth: 1)
                    )

                HStack(spacing: 10) {
                    Button {
                        if let value = UIPasteboard.general.string {
                            text = value
                        }
                    } label: {
                        Label("Вставить", systemImage: "doc.on.clipboard")
                            .font(.system(size: 13, weight: .semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                            .background(Color.rawlineCardSoft)
                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(.white)

                    Button {
                        Task {
                            isSaving = true
                            let ok = await manager.saveSubscriptionURL(text)
                            isSaving = false
                            if ok { dismiss() }
                        }
                    } label: {
                        Group {
                            if isSaving {
                                ProgressView().tint(.white)
                            } else {
                                Text("Сохранить")
                                    .font(.system(size: 13, weight: .bold))
                            }
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(Color.rawlineAccentDeep)
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(.white)
                    .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isSaving)
                    .opacity(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? 0.5 : 1)
                }

                if let error = manager.errorMessage {
                    Text(error)
                        .font(.system(size: 12))
                        .foregroundStyle(Color.rawlineDanger)
                }

                Spacer()
            }
            .padding(20)
            .background(Color.rawlineBackground.ignoresSafeArea())
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Закрыть") { dismiss() }
                        .foregroundStyle(Color.rawlineTextMuted)
                }
            }
            .onAppear {
                text = manager.subscriptionURL
            }
        }
        .preferredColorScheme(.dark)
    }
}

#Preview {
    ContentView()
        .environmentObject(SubscriptionManager.shared)
}
