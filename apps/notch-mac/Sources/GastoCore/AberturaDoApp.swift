import CoreServices
import Foundation

/// Quando abrir o TuttiDash mostra o painel, e não só o ícone da barra de menus.
public enum AberturaDoApp {
    /// O app acabou de abrir. `evento` é o evento atual em `applicationDidFinishLaunching`.
    ///
    /// Finder, Launchpad, Spotlight e `open` mandam «abrir aplicativo» sem marca. Aberto como item de
    /// início da sessão ou serviço, o macOS põe a marca (`AERegistry.h`), e o app fica discreto.
    /// Quem abre com opções na linha de comando diz nelas o que quer ver.
    public static func mostraPainel(evento: NSAppleEventDescriptor?, argumentos: [String],
                                    primeiraAbertura: Bool) -> Bool {
        if argumentos.contains("--painel") || argumentos.contains("--foto-painel") { return true }
        if primeiraAbertura || argumentos.dropFirst().contains(where: { $0.hasPrefix("--") }) { return false }
        guard let evento, evento.eventID == AEEventID(kAEOpenApplication) else { return false }
        let marca = evento.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue
        return marca != keyAELaunchedAsLogInItem && marca != keyAELaunchedAsServiceItem
    }

    /// O app já rodava e foi aberto de novo. Com o painel na tela, o macOS já o traz para a frente.
    /// Não vale perguntar por qualquer janela visível: a pílula do notch também é uma.
    public static func mostraPainelAoReabrir(painelNaTela: Bool) -> Bool { !painelNaTela }
}
