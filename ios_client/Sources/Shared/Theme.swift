import SwiftUI

extension Color {
    init(hex: UInt32) {
        self.init(
            .sRGB,
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255,
            opacity: 1
        )
    }

    static let rawlineBackground = Color(hex: 0x090D16)
    static let rawlineCard = Color(hex: 0x111827)
    static let rawlineCardSoft = Color(hex: 0x0E1522)
    static let rawlineStroke = Color(hex: 0x1F2A3C)
    static let rawlineAccent = Color(hex: 0x4FD1FF)
    static let rawlineAccentDeep = Color(hex: 0x2563EB)
    static let rawlineMint = Color(hex: 0x34D399)
    static let rawlineDanger = Color(hex: 0xF87171)
    static let rawlineTextMuted = Color(hex: 0x8A9BB4)
}

/// Тёмная «бенто»-карточка: мягкий фон, тонкая обводка, крупный радиус.
struct BentoCard: ViewModifier {
    var padding: CGFloat = 18

    func body(content: Content) -> some View {
        content
            .padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 26, style: .continuous)
                    .fill(Color.rawlineCard)
                    .overlay(
                        RoundedRectangle(cornerRadius: 26, style: .continuous)
                            .stroke(Color.rawlineStroke, lineWidth: 1)
                    )
            )
    }
}

extension View {
    func bento(padding: CGFloat = 18) -> some View {
        modifier(BentoCard(padding: padding))
    }
}
