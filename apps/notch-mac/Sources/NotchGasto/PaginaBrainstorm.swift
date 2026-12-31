import AppKit
import SwiftUI
import GastoCore

/// A ideia aberta no Brainstorm. Vive fora da página: trocar de tela não zera.
/// O conteúdo e a gravação são de `IdeiasSalvas`; aqui fica o que é só da tela.
final class SessaoBrainstorm: ObservableObject {
    static let parado = "Pronto"
    /// A única que usa a pasta e a Lixeira reais.
    static let compartilhada = SessaoBrainstorm(ideias: IdeiasSalvas(
        pasta: Configuracao.pastaApp(home: FileManager.default.homeDirectoryForCurrentUser)
            .appendingPathComponent("ideias", isDirectory: true),
        relogio: { Date() },
        agendar: { atraso, tarefa in DispatchQueue.main.asyncAfter(deadline: .now() + atraso, execute: tarefa) },
        lixeira: { try FileManager.default.trashItem(at: $0, resultingItemURL: nil) },
        gravar: IdeiasSalvas.gravarNoDisco))
    /// `nil` = o Brainstorm não foi aberto nesta execução. Ler daqui não cria pasta nem trava.
    private(set) static weak var viva: SessaoBrainstorm?

    static let mensagemInicial: ChatMessage =
        .doApp("Descreva a ideia. Eu aponto o furo e proponho itens para a caixa ao lado.")
    static let chaveProjeto = "brainstorm.projeto"
    static let chaveRepositorio = "brainstorm.repo"
    static let chaveAviso = "brainstorm.avisoOndeFica"

    let ideias: IdeiasSalvas
    @Published private(set) var aberta: UUID?
    /// O card na folha de edição e a ideia dele, que pode deixar de ser a aberta.
    struct CardNaFolha: Identifiable {
        let ideia: UUID
        let story: UserStory
        var id: UUID { story.id }
    }

    @Published private(set) var naFolha: CardNaFolha?
    /// Do app inteiro: a falta de login de qualquer ideia destaca o botão.
    @Published var precisaLogin = false
    /// O norte do último projeto conferido: por que os cards vão sair sem ele. Não trava a tela.
    @Published var norteConferido: NorteProjeto.Conferencia?
    /// A pessoa já leu onde as ideias ficam.
    @Published private(set) var avisoLido = UserDefaults.standard.bool(forKey: chaveAviso)

    private let semIdeia = IdeiaBrainstorm(id: UUID(), contexto: .semProjeto, repositorio: "", criadaEm: Date())

    init(ideias: IdeiasSalvas) {
        self.ideias = ideias
        ideias.aoMudar = { [weak self] in self?.objectWillChange.send() }
        Self.viva = self
    }

    /// A ideia na tela. Sem nenhuma aberta, uma vazia que não aceita mudança.
    var atual: IdeiaBrainstorm { aberta.flatMap(ideias.ideia) ?? semIdeia }

    /// Muda a ideia aberta. Resposta que chega depois usa `ideias.mudar` com o id de quem pediu.
    @discardableResult
    func mudar<T>(_ m: (inout IdeiaBrainstorm) -> T) -> T? { aberta.flatMap { ideias.mudar($0, m) } }

    /// Campo de texto preso à ideia em que foi montado: ao trocar, o campo antigo não escreve na nova.
    func ligacao(_ campo: WritableKeyPath<IdeiaBrainstorm, String>) -> Binding<String> {
        let id = aberta
        return Binding(
            get: { [ideias] in id.flatMap(ideias.ideia)?[keyPath: campo] ?? "" },
            set: { [ideias] novo in if let id { ideias.mudar(id) { $0[keyPath: campo] = novo } } })
    }

    /// Muda quando o agente troca o texto da caixa: o campo começa outro, sem o Desfazer de antes.
    @Published private(set) var textoDoAgente = 0

    func agenteTrocouOTexto(de id: UUID) { if id == aberta { textoDoAgente += 1 } }

    // MARK: Folha do card

    func abrirFolha(_ story: UserStory) { naFolha = aberta.map { CardNaFolha(ideia: $0, story: story) } }

    func fecharFolha() { naFolha = nil }

    // MARK: Abrir

    /// Pode ser chamada quantas vezes for (a transição entre telas monta a página duas vezes):
    /// não grava, não cria arquivo e, com uma ideia aberta, não troca.
    func preparar(_ projetos: [ProjetoCadastro]) {
        guard ideias.tentarTrava() else { return }
        if let aberta, ideias.ideia(aberta) != nil {
            ideias.adotarPrincipal(aberta, projetos: projetos)
            return
        }
        abrirInicial(projetos)
    }

    private func abrirInicial(_ projetos: [ProjetoCadastro]) {
        let guardado = UserDefaults.standard
        aberta = ideias.abrirInicial(escolhido: guardado.string(forKey: Self.chaveProjeto) ?? "",
                                     repositorio: guardado.string(forKey: Self.chaveRepositorio) ?? "",
                                     projetos: projetos)
    }

    func abrir(_ id: UUID?) {
        guard let id, ideias.ideia(id) != nil else { return }
        aberta = id
        guardarEscolha()
    }

    func abrirProjeto(_ id: String) { abrir(ideias.abrir(projeto: id)) }

    /// No projeto e no repositório da ideia aberta, quando ainda valem.
    func novaIdeia(_ projetos: [ProjetoCadastro]) {
        let i = atual
        let contexto = ContextoBrainstorm.daNovaIdeia(aberta: aberta == nil ? nil : i.contexto, em: projetos)
        var repositorio = ""
        if contexto == i.contexto,
           case .pronto = ContextoBrainstorm.resolver(contexto, repositorio: i.repositorio, em: projetos) {
            repositorio = i.repositorio
        }
        abrir(ideias.nova(contexto: contexto, repositorio: repositorio))
    }

    func trocarRepositorio(_ slug: String) -> Bool {
        guard mudar({ $0.trocarRepositorio(slug) }) == true else { return false }
        guardarEscolha()
        return true
    }

    /// Projeto e repositório da última escolha. A versão anterior do app lê as mesmas chaves.
    private func guardarEscolha() {
        guard case .projeto(let id) = atual.contexto else { return }
        UserDefaults.standard.set(id, forKey: Self.chaveProjeto)
        UserDefaults.standard.set(atual.repositorio, forKey: Self.chaveRepositorio)
    }

    /// Vai para a Lixeira. Depois abre a ideia seguinte do mesmo projeto.
    func apagar(_ id: UUID, projetos: [ProjetoCadastro]) throws {
        let contexto = ideias.ideia(id)?.contexto
        try ideias.apagar(id)
        AgenteBrainstorm.esquecer(ideia: id)
        guard aberta == id else { return }
        aberta = nil
        if case .projeto(let projeto)? = contexto, projetos.contains(where: { $0.projetoID == projeto }) {
            abrir(ideias.abrir(projeto: projeto))
        } else {
            abrirInicial(projetos)
        }
    }

    func entendiOndeFica() {
        avisoLido = true
        UserDefaults.standard.set(true, forKey: Self.chaveAviso)
    }
}

/// Tela nativa de Brainstorm no painel do TuttiDash.
/// Fluxo: chat (itens) → idéia reescrita → histórias → Linear.
struct PaginaBrainstorm: View {
    var modelo: ModeloNotch
    @ObservedObject private var sessao = SessaoBrainstorm.compartilhada
    /// Repositório à espera de confirmação: os cards na tela são do anterior.
    @State private var trocaPendente: TrocaRepositorio?
    /// Ideia à espera de confirmação para ir à Lixeira.
    @State private var apagando: UUID?

    private var ideias: IdeiasSalvas { sessao.ideias }
    private var ideia: IdeiaBrainstorm { sessao.atual }
    private var stories: [UserStory] { ideia.quadro.cards }
    private var fase: FaseCards { ideia.quadro.fase }
    /// Gerando ou enviando cards.
    private var isGenerating: Bool { fase != .livre }
    private var status: String {
        get { ideia.status ?? SessaoBrainstorm.parado }
        nonmutating set { sessao.mudar { $0.status = newValue } }
    }
    /// Projetos do cadastro. A tela escolhe entre eles sem mexer no principal.
    private var projetos: [ProjetoCadastro] { modelo.config.projetos }
    /// O contexto gravado na ideia, conferido com o cadastro de agora. É ele que dá o
    /// repositório, o norte e o projeto do Linear onde os cards nascem.
    private var resolvido: ContextoBrainstorm.Resolvido {
        ContextoBrainstorm.resolver(ideia.contexto, repositorio: ideia.repositorio, em: projetos)
    }
    /// O projeto da ideia, mesmo com o repositório dela fora do cadastro.
    private var projetoAtual: ProjetoCadastro? {
        guard case .projeto(let id) = ideia.contexto else { return nil }
        return projetos.first { $0.projetoID == id }
    }
    /// Repositórios que viram etiqueta `repo:<slug>` (só valem os do projeto atual).
    private var repositorios: [RepositorioCadastro] {
        ContextoBrainstorm(projeto: projetoAtual).repositoriosDoProjeto
    }
    /// O que os agentes leem e o que vai na etiqueta do card. Vazio quando a ideia está travada.
    private var contexto: ContextoBrainstorm {
        if case .pronto(let c) = resolvido { return c }
        return ContextoBrainstorm(projeto: nil)
    }
    /// O que trava agente, cards e envio desta ideia, com o motivo.
    private var travaBase: String? { TravaBrainstorm.base(bloqueio: ideias.bloqueio, contexto: resolvido) }

    private var lanes: [String] { Agentes.ordemPainelLanes }

    init(modelo: ModeloNotch) {
        self.modelo = modelo
    }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    linhaDaIdeia
                    avisosDasIdeias
                    if let conferido = sessao.norteConferido, conferido.projetoID == projetoAtual?.projetoID,
                       let aviso = conferido.aviso {
                        Label(aviso, systemImage: "exclamationmark.triangle")
                            .fontePainel(11.5)
                            .foregroundStyle(TemaPainel.amarelo)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    passosFluxo
                    avisosDoContexto
                    // Chat e ideia lado a lado: a conversa alimenta a caixa da direita,
                    // e a página deixa de empilhar dois blocos que ficavam quase vazios.
                    HStack(alignment: .top, spacing: 14) {
                        chatSection
                        VStack(spacing: 14) {
                            ideaSection
                            gerarBar
                        }
                        .frame(width: 460)
                    }
                    storiesSection
                }
                .padding(.horizontal, 22)
                .padding(.vertical, 8)
            }
            .background(Color.clear)

            if !stories.isEmpty {
                footerBar
            }
        }
        .onAppear { sessao.preparar(projetos) }
        .onChange(of: projetos) { _, novos in sessao.preparar(novos) }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            if ideias.bloqueio != nil { sessao.preparar(projetos) }
        }
        .task(id: projetoAtual?.projetoID ?? "") {
            // Confere o norte do projeto do contexto ao abrir e ao trocar de projeto
            // (busca a main); não trava a tela.
            guard let p = projetoAtual else { sessao.norteConferido = nil; return }
            let e = await Task.detached { NorteProjeto.estado(p, buscar: true) }.value
            // Trocou de projeto enquanto lia: o aviso já é de outro.
            guard !Task.isCancelled else { return }
            sessao.norteConferido = .init(projetoID: p.projetoID, aviso: NorteProjeto.avisoBrainstorm(e))
        }
        .alert("Trocar o contexto do Brainstorm?", isPresented: trocandoRepositorio) {
            Button("Cancelar", role: .cancel) { trocaPendente = nil }
            Button("Trocar", role: .destructive) {
                if let t = trocaPendente { aplicarTroca(t) }
            }
        } message: {
            Text(mensagemTroca)
        }
        .alert("Apagar esta ideia?", isPresented: confirmandoApagar) {
            Button("Cancelar", role: .cancel) { apagando = nil }
            Button("Apagar", role: .destructive) { apagar() }
        } message: {
            Text(mensagemApagar)
        }
        .alert("Gerar as histórias de novo?", isPresented: confirmandoGeracao) {
            Button("Cancelar", role: .cancel) { sessao.mudar { $0.quadro.cancelarConfirmacao() } }
            Button("Gerar de novo", role: .destructive) { generateStories(confirmado: true) }
        } message: {
            Text("\(ideia.quadro.confirmacao ?? stories.count) cards ainda não enviados serão substituídos, com as edições que você fez. Os já enviados não mudam.")
        }
        .sheet(item: Binding(get: { sessao.naFolha }, set: { if $0 == nil { sessao.fecharFolha() } })) { aberto in
            let story = aberto.story
            let nova = ideias.ideia(aberto.ideia)?.quadro.cards.contains { $0.id == story.id } != true
            EditStorySheet(story: story, lanes: lanes, criando: nova, norteAtivo: norteNaConversa, onSave: { updated in
                if let updated { avisarSeNaoSalvou(ideias.mudar(aberto.ideia) { $0.guardarCard(updated) }) }
                sessao.fecharFolha()
            }, onRemove: {
                avisarSeNaoSalvou(ideias.mudar(aberto.ideia) { $0.removerCard(story.id) })
                sessao.fecharFolha()
            })
        }
    }

    /// `false` = o card foi enviado com a folha aberta, e salvar criaria um segundo no Linear.
    /// `nil` = a ideia dele foi apagada.
    private func avisarSeNaoSalvou(_ salvou: Bool?) {
        switch salvou {
        case true?: break
        case false?:
            CentralAvisos.compartilhada.info(
                String(localized: "Este card já foi ao Linear"),
                String(localized: "Ele foi enviado, ou pode ter sido, enquanto estava aberto. A mudança não foi salva."))
        case nil:
            CentralAvisos.compartilhada.info(
                String(localized: "Esta ideia não existe mais"),
                String(localized: "A mudança não foi salva: ela foi apagada enquanto o card estava aberto."))
        }
    }

    // MARK: - Ideias

    /// À esquerda, a ideia; à direita, o projeto e o repositório dela.
    private var linhaDaIdeia: some View {
        HStack(spacing: 8) {
            menuDaIdeia
            Spacer(minLength: 8)
            if sessao.aberta != nil {
                seletorProjeto
                seletorRepositorio
            }
        }
        .disabled(ideias.bloqueio != nil)
        .padding(.horizontal, 2)
    }

    private var menuDaIdeia: some View {
        Menu {
            Button { sessao.novaIdeia(projetos) } label: { Label("Nova ideia", systemImage: "plus") }
            if let p = projetoAtual { secaoDeIdeias(Text(p.nome), ideias.lista(projeto: p.projetoID)) }
            secaoDeIdeias(Text("Sem projeto"), ideias.semProjeto)
            secaoDeIdeias(Text("Fora do cadastro"), ideias.foraDoCadastro(projetos))
            if !ideias.problemas.isEmpty {
                Section {
                    Text("\(ideias.problemas.count) ideias não puderam ser abertas")
                    Button { NSWorkspace.shared.activateFileViewerSelecting(ideias.pastasComProblema) } label: {
                        Label("Mostrar no Finder", systemImage: "folder")
                    }
                }
            }
            Divider()
            Button(role: .destructive) { apagando = sessao.aberta } label: {
                Label("Apagar ideia…", systemImage: "trash")
            }
            .disabled(sessao.aberta.map { ideias.soNaMemoria($0) || ideias.travaApagar($0) != nil } ?? true)
        } label: {
            etiquetaDeMenu("lightbulb", nomeDaIdeia, largura: 360, cor: Aurora.acento)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("Ideias salvas neste Mac: abrir outra, começar uma nova ou apagar esta.")
    }

    private var nomeDaIdeia: String {
        ideias.soNaMemoria(ideia.id) ? String(localized: "Nova ideia") : ideia.titulo
    }

    @ViewBuilder
    private func secaoDeIdeias(_ titulo: Text, _ ids: [UUID]) -> some View {
        if !ids.isEmpty {
            Section {
                ForEach(ids, id: \.self) { id in
                    if let i = ideias.ideia(id) {
                        Button { sessao.abrir(id) } label: {
                            if id == sessao.aberta {
                                Label(rotuloDaIdeia(i), systemImage: "checkmark")
                            } else {
                                Text(rotuloDaIdeia(i))
                            }
                        }
                    }
                }
            } header: { titulo }
        }
    }

    /// «Aviso de rega · 4 histórias · 30/12».
    private func rotuloDaIdeia(_ i: IdeiaBrainstorm) -> String {
        var partes = [i.titulo]
        if !i.quadro.cards.isEmpty { partes.append(String(localized: "\(i.quadro.cards.count) histórias")) }
        partes.append(i.alteradaEm.formatted(.dateTime.day(.twoDigits).month(.twoDigits)))
        return partes.joined(separator: " · ")
    }

    /// O botão dos menus da linha de contexto.
    private func etiquetaDeMenu(_ icone: String, _ texto: String, largura: CGFloat, cor: Color) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icone).font(.system(size: 9, weight: .semibold)).accessibilityHidden(true)
            Text(texto)
                .font(.system(size: 10.5, weight: .semibold, design: .rounded))
                .lineLimit(1)
                .truncationMode(.tail)
                .frame(maxWidth: largura, alignment: .leading)
            Image(systemName: "chevron.down").font(.system(size: 8, weight: .semibold))
        }
        .foregroundStyle(cor)
        .padding(.horizontal, 9)
        .frame(height: 24)
        .background(Capsule().fill(cor.opacity(0.12)))
        .overlay(Capsule().strokeBorder(cor.opacity(0.28), lineWidth: 1))
    }

    @ViewBuilder
    private var avisosDasIdeias: some View {
        if let bloqueio = ideias.bloqueio {
            aviso(bloqueio, icone: "lock", cor: TemaPainel.amarelo, botao: "Tentar de novo") {
                sessao.preparar(projetos)
            }
        } else {
            if let motivo = sessao.aberta.flatMap({ ideias.falhas[$0] }) ?? ideias.falhas.values.sorted().first {
                aviso(String(localized: "Não salvo: \(motivo)"), icone: "exclamationmark.triangle",
                      cor: Aurora.vermelho, botao: "Tentar de novo") { ideias.salvarTudo() }
            }
            if !sessao.avisoLido {
                aviso(String(localized: "As ideias ficam salvas só neste Mac. O texto vai para o provedor do modelo, e o CLI do agente guarda a própria cópia da conversa."),
                      icone: "internaldrive", cor: Aurora.texto2, botao: "Entendi") { sessao.entendiOndeFica() }
            }
        }
    }

    private func aviso(_ texto: String, icone: String, cor: Color, botao: LocalizedStringKey,
                       acao: @escaping () -> Void) -> some View {
        HStack(spacing: 10) {
            Label(texto, systemImage: icone)
                .fontePainel(11.5)
                .foregroundStyle(cor)
                .fixedSize(horizontal: false, vertical: true)
            Button(botao, action: acao).buttonStyle(EstiloBotaoSecundario(compacto: true))
            Spacer(minLength: 0)
        }
    }

    // MARK: Apagar

    private var confirmandoApagar: Binding<Bool> {
        Binding(get: { apagando != nil }, set: { if !$0 { apagando = nil } })
    }

    /// Quantas pendências cabem no alerta antes de só contar.
    private static let tetoPendencias = 6

    private var mensagemApagar: String {
        guard let id = apagando, let i = ideias.ideia(id) else { return "" }
        var linhas = [String(localized: "«\(i.titulo)» vai para a Lixeira, com a conversa, o resumo e os cards.")]
        func lista(_ titulo: String, _ itens: [String]) {
            guard !itens.isEmpty else { return }
            linhas += ["", titulo] + itens.prefix(Self.tetoPendencias).map { "• \($0)" }
            if itens.count > Self.tetoPendencias {
                linhas.append(String(localized: "e mais \(itens.count - Self.tetoPendencias)"))
            }
        }
        let p = ideias.pendencias(id)
        lista(String(localized: "Podem já estar no Linear:"), p.incertos)
        lista(String(localized: "Já no Linear, e continuam lá:"), p.enviados.map { e in
            let partes = [e.identifier, e.url].compactMap { $0 }
            return partes.isEmpty ? String(localized: "card sem número") : partes.joined(separator: " · ")
        })
        return linhas.joined(separator: "\n")
    }

    private func apagar() {
        guard let id = apagando else { return }
        apagando = nil
        do {
            try sessao.apagar(id, projetos: projetos)
        } catch {
            CentralAvisos.compartilhada.erro(String(localized: "A ideia não foi apagada"), error.localizedDescription)
        }
    }

    // MARK: - Passos

    private var passoAtual: Int {
        if stories.contains(where: \.approved) { return 3 }
        if !stories.isEmpty { return 2 }
        return 1
    }

    private var passosFluxo: some View {
        HStack(spacing: 8) {
            passo(1, "Ideia")
            chevron
            passo(2, "Histórias")
            chevron
            passo(3, "Linear")
            Spacer(minLength: 8)
        }
        .padding(.horizontal, 2)
        .padding(.bottom, 2)
    }

    // MARK: - Contexto (projeto e repositório)

    /// Troca de repositório à espera de confirmação. `nil` = voltar ao principal.
    private struct TrocaRepositorio: Equatable {
        var para: RepositorioCadastro?
    }

    /// O que o contexto não entrega. Some quando está tudo no lugar: nada trava a tela,
    /// mas o dono sabe por que o card não anda.
    @ViewBuilder
    private var avisosDoContexto: some View {
        if let p = contexto.projeto {
            if contexto.repo.trimmingCharacters(in: .whitespaces).isEmpty {
                Label("Contexto \(p.nome) sem pasta: o chat e as histórias precisam do repositório. Defina em Ajustes › Projetos.",
                      systemImage: "folder.badge.questionmark")
                    .fontePainel(11.5)
                    .foregroundStyle(TemaPainel.amarelo)
                    .fixedSize(horizontal: false, vertical: true)
            } else if !p.ativo {
                Label("Contexto em \(p.nome), que está parado: os cards saem no Linear, mas o dispatcher não pega eles até o projeto ser ligado.",
                      systemImage: "pause.circle")
                    .fontePainel(11.5)
                    .foregroundStyle(TemaPainel.amarelo)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// Projeto do contexto: o repositório lido pelo agente, o norte dos cards e o
    /// projeto do Linear onde eles nascem. Só esta tela muda; o dispatcher continua
    /// no principal de Ajustes › Projetos.
    private var seletorProjeto: some View {
        Menu {
            if projetos.isEmpty {
                Text("Nenhum projeto em Ajustes › Projetos")
            } else {
                ForEach(projetos) { p in
                    Button { if p.projetoID != projetoAtual?.projetoID { sessao.abrirProjeto(p.projetoID) } } label: {
                        if p.projetoID == projetoAtual?.projetoID {
                            Label(rotuloProjeto(p), systemImage: "checkmark")
                        } else {
                            Text(rotuloProjeto(p))
                        }
                    }
                }
            }
        } label: {
            etiquetaDeMenu("folder", nomeDoProjeto, largura: 200, cor: Aurora.azul)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("Projeto do contexto: o norte e o projeto do Linear dos cards. Não troca o principal que o dispatcher trabalha.")
    }

    private var nomeDoProjeto: String {
        if let p = projetoAtual { return p.nome }
        return resolvido == .foraDoCadastro ? String(localized: "Fora do cadastro") : String(localized: "Sem projeto")
    }

    /// Slug da ideia que saiu do projeto.
    private var repositorioAusente: String? {
        if case .semRepositorio(let slug) = resolvido { return slug }
        return nil
    }

    private var travaRepositorio: String? {
        TravaBrainstorm.trocarRepositorio(fase: fase, incertos: ideia.incertos.count)
    }

    /// Repositório do card quando o projeto tem mais de um (FRA-711). O slug vai na
    /// etiqueta `repo:<slug>` do card; é assim que o dispatcher escolhe a pasta.
    @ViewBuilder
    private var seletorRepositorio: some View {
        if repositorios.count > 1 || repositorioAusente != nil {
            Menu {
                Button { pedirTroca(nil) } label: {
                    if ideia.repositorio.isEmpty {
                        Label("principal (sem etiqueta)", systemImage: "checkmark")
                    } else {
                        Text("principal (sem etiqueta)")
                    }
                }
                ForEach(repositorios, id: \.slug) { r in
                    Button { pedirTroca(r) } label: {
                        if r.slug == ideia.repositorio {
                            Label(r.slug, systemImage: "checkmark")
                        } else {
                            Text(r.slug)
                        }
                    }
                }
            } label: {
                etiquetaDeMenu(repositorioAusente == nil ? "shippingbox" : "exclamationmark.triangle",
                               ideia.repositorio.isEmpty ? "repo principal" : "repo:\(ideia.repositorio)",
                               largura: 150, cor: repositorioAusente == nil ? Aurora.violeta : Aurora.ambar)
                    .opacity(travaRepositorio == nil ? 1 : 0.55)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .disabled(travaRepositorio != nil)
            .help(travaRepositorio ?? String(localized: "Repositório deste contexto: a pasta que o agente lê e a etiqueta repo:<slug> do card. Sem escolha, vale o principal."))
        }
    }

    /// Nome no menu: diz quem é o principal (dispatcher) e quem está parado.
    private func rotuloProjeto(_ p: ProjetoCadastro) -> String {
        var partes = [p.nome]
        if p.projetoID == ProjetosConfig.padrao(projetos)?.projetoID { partes.append("principal") }
        if !p.ativo { partes.append("parado") }
        return partes.joined(separator: " · ")
    }

    private var mensagemTroca: String {
        guard let troca = trocaPendente else { return "" }
        let de = ideia.repositorio.isEmpty ? "o principal" : ideia.repositorio
        let para = troca.para?.slug ?? "o principal"
        return String(localized: "O quadro tem \(stories.count) histórias do repositório \(de). Ao trocar para \(para), ele é zerado para não mandar card ao repositório errado. O chat e a ideia ficam.")
    }

    private var trocandoRepositorio: Binding<Bool> {
        Binding(get: { trocaPendente != nil },
                set: { if !$0 { trocaPendente = nil } })
    }

    private var confirmandoGeracao: Binding<Bool> {
        Binding(get: { ideia.quadro.confirmacao != nil },
                set: { if !$0 { sessao.mudar { $0.quadro.cancelarConfirmacao() } } })
    }

    /// Trocar de repositório zera o quadro. Sem card a perder, troca direto.
    private func pedirTroca(_ r: RepositorioCadastro?) {
        guard (r?.slug ?? "") != ideia.repositorio, travaRepositorio == nil else { return }
        let troca = TrocaRepositorio(para: r)
        if stories.isEmpty { aplicarTroca(troca) } else { trocaPendente = troca }
    }

    private func aplicarTroca(_ troca: TrocaRepositorio) {
        trocaPendente = nil
        guard sessao.trocarRepositorio(troca.para?.slug ?? "") else { return }
        status = troca.para.map { "Repositório: \($0.slug)" } ?? "Repositório: o principal"
    }

    private var chevron: some View {
        Image(systemName: "chevron.right")
            .font(.system(size: 8, weight: .bold))
            .foregroundStyle(Aurora.apagado)
    }

    private func passo(_ n: Int, _ titulo: String) -> some View {
        let ativo = passoAtual >= n
        return HStack(spacing: 6) {
            Text("\(n)")
                .font(.system(size: 9.5, weight: .bold, design: .rounded))
                .foregroundStyle(ativo ? Aurora.tinta : Aurora.mudo)
                .frame(width: 18, height: 18)
                .background(Circle().fill(ativo ? AnyShapeStyle(Aurora.gradienteBotao)
                                                : AnyShapeStyle(Color.white.opacity(0.07))))
            Text(titulo)
                .font(.system(size: 11.5, weight: ativo ? .semibold : .regular, design: .rounded))
                .foregroundStyle(ativo ? Aurora.texto : Aurora.mudo)
        }
    }

    // MARK: - Ideia

    private var ideaSection: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .top) {
                RotuloSecao(titulo: String(localized: "Ideia"), icone: "sparkles", cor: Aurora.acento)
                Spacer(minLength: 12)
                VStack(alignment: .trailing, spacing: 3) {
                    if ideia.reescrevendo { EfeitoThinking() }
                    linhasDeStatus(motivo: motivoDoCartao, comStatus: !ideia.reescrevendo)
                }
            }
            Text("Gerar ideia no chat reúne a conversa e os itens marcados. Continuar o chat e gerar de novo acrescenta. A caixa continua editável.")
                .font(.system(size: 11, design: .rounded))
                .foregroundStyle(Aurora.mudo)
                .fixedSize(horizontal: false, vertical: true)

            campoDaIdeia
                .font(.system(size: 13, design: .rounded))
                .foregroundStyle(Aurora.texto)
                .scrollContentBackground(.hidden)
                .frame(minHeight: 92)
                .padding(9)
                .background(RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.black.opacity(0.22)))
                .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.08), lineWidth: 1))
        }
        .padding(14)
        .vidroAurora(raio: 16)
    }

    /// Sem a trava não há campo: `disabled` não impede o `TextEditor` de receber texto do teclado.
    @ViewBuilder
    private var campoDaIdeia: some View {
        if ideias.bloqueio == nil {
            TextEditor(text: sessao.ligacao(\.ideia))
                .background(AvisaODesfazer(texto: sessao.ligacao(\.ideia)))
                // Campo novo por ideia e por texto do agente: sem isto, «Desfazer» aplicaria o que
                // foi digitado antes sobre um texto que já é outro.
                .id([AnyHashable(sessao.aberta), AnyHashable(sessao.textoDoAgente)])
        } else {
            Color.clear
        }
    }

    /// O status e, quando a ação principal está travada, o motivo. Um não esconde o outro.
    @ViewBuilder
    private func linhasDeStatus(motivo: String?, comStatus: Bool = true) -> some View {
        let linhas = TravaBrainstorm.linhas(status: status, parado: SessaoBrainstorm.parado, motivo: motivo)
        if comStatus, let texto = linhas.status {
            Text(texto)
                .font(.system(size: 11, design: .rounded))
                .foregroundStyle(Aurora.texto2)
                .multilineTextAlignment(.trailing)
                .lineLimit(3)
                .fixedSize(horizontal: false, vertical: true)
                .help(texto)
        }
        if let texto = linhas.motivo {
            Text(texto)
                .font(.system(size: 11, weight: .medium, design: .rounded))
                .foregroundStyle(Aurora.texto2)
                .multilineTextAlignment(.trailing)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var travaHistorias: String? {
        TravaBrainstorm.gerarHistorias(ideia: ideia.ideia, reescrevendo: ideia.reescrevendo, fase: fase,
                                       incertos: ideia.incertos.count, base: travaBase)
    }
    private var motivoDoCartao: String? {
        TravaBrainstorm.cartaoIdeia(ideia: ideia.ideia, temNovidade: temNovidade, reescrevendo: ideia.reescrevendo,
                                    respondendo: ideia.respondendo, fase: fase, incertos: ideia.incertos.count,
                                    base: travaBase)
    }
    private var travaMensagem: String? {
        TravaBrainstorm.enviarMensagem(texto: ideia.rascunho, respondendo: ideia.respondendo, base: travaBase)
    }
    private var travaCards: String? { TravaBrainstorm.mexerNosCards(fase: fase, base: travaBase) }

    // MARK: - Chat (auxiliar)

    private var chatSection: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 8) {
                RotuloSecao(titulo: "Chat", icone: "bubble.left.and.bubble.right", cor: Aurora.azul)
                Spacer(minLength: 8)
                Button { AgenteBrainstorm.abrirLogin() } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "person.crop.circle.badge.checkmark")
                            .font(.system(size: 10, weight: .semibold))
                        Text("Entrar no Claude")
                    }
                    .foregroundStyle(sessao.precisaLogin ? Aurora.ambar : Color.white.opacity(0.92))
                }
                .buttonStyle(EstiloBotaoSecundario(compacto: true))
                .overlay { if sessao.precisaLogin { Capsule().strokeBorder(Aurora.ambar, lineWidth: 1.5) } }
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach([SessaoBrainstorm.mensagemInicial] + ideia.mensagens) { msg in
                        HStack {
                            if msg.isAgent {
                                agentBubble(msg)
                                Spacer(minLength: 24)
                            } else {
                                Spacer(minLength: 24)
                                VStack(alignment: .trailing, spacing: 4) {
                                    userBubble(msg.text)
                                    if ideia.semResposta(msg) { semResposta(msg) }
                                }
                            }
                        }
                    }
                    if ideia.respondendo {
                        HStack {
                            EfeitoThinking()
                            Spacer(minLength: 24)
                        }
                    }
                }
            }
            .frame(minHeight: 160, maxHeight: 280)

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(LenteBrainstorm.disponiveis(temNorte: norteNaConversa)) { lente in
                        Button { enviar(texto: lente.rotuloNaTela, lente: lente) } label: {
                            Text(lente.rotuloNaTela)
                                .font(.system(size: 10.5, weight: .medium, design: .rounded))
                                .foregroundStyle(Aurora.texto2)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 5)
                                .background(Capsule().fill(Color.white.opacity(0.05)))
                                .overlay(Capsule().strokeBorder(Color.white.opacity(0.10), lineWidth: 1))
                        }
                        .buttonStyle(Pressionavel())
                        .opacity(travaBase == nil ? 1 : 0.55)
                        .disabled(ideia.respondendo || travaBase != nil)
                        .help(travaBase ?? lente.pedidoNaTela)
                    }
                }
            }

            Button(action: gerarIdeia) {
                HStack(spacing: 7) {
                    if ideia.reescrevendo { ProgressView().controlSize(.small) }
                    Text(ideia.reescrevendo ? "Gerando ideia…" : "Gerar ideia")
                }
            }
            .buttonStyle(EstiloBotaoPrincipal())
            .disabled(travaIdeia != nil)
            .help(travaIdeia ?? "")

            HStack(spacing: 8) {
                TextField("", text: sessao.ligacao(\.rascunho),
                          prompt: Text("Pergunte ou descreva a ideia…").foregroundColor(Aurora.mudo))
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5, design: .rounded))
                    .foregroundStyle(Aurora.texto)
                    .tint(Aurora.acento)
                    .padding(.horizontal, 11)
                    .frame(height: 36)
                    .background(Capsule().fill(Color.black.opacity(0.24)))
                    .overlay(Capsule().strokeBorder(Color.white.opacity(0.10), lineWidth: 1))
                    .onSubmit { enviar(texto: nil) }
                    .id(sessao.aberta)
                    .disabled(travaBase != nil)

                Button { enviar(texto: nil) } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 13, weight: .bold))
                        .foregroundStyle(travaMensagem == nil ? Aurora.tinta : Aurora.texto2)
                        .frame(width: 32, height: 32)
                        .background(FundoBotaoPrincipal(forma: Circle(), ligado: travaMensagem == nil))
                }
                .buttonStyle(Pressionavel())
                .disabled(travaMensagem != nil)
                .help(travaMensagem ?? String(localized: "Enviar mensagem"))
                .accessibilityLabel("Enviar mensagem")
            }
        }
        .padding(14)
        .vidroAurora(raio: 16)
    }

    /// Palavra “Thinking” com um brilho que atravessa as letras, como no chat do Cursor.
    private struct EfeitoThinking: View {
        private var rotulo: some View {
            Text("Thinking").fontePainel(14, .medium)
        }

        var body: some View {
            TimelineView(.animation(minimumInterval: 1.0 / 30.0)) { contexto in
                let ciclo = 1.6
                let fase = contexto.date.timeIntervalSinceReferenceDate
                    .truncatingRemainder(dividingBy: ciclo) / ciclo
                rotulo
                    .foregroundStyle(PV.apagado)
                    .overlay {
                        GeometryReader { geo in
                            let largura = geo.size.width
                            LinearGradient(
                                colors: [.clear, Color.white.opacity(0.92), .clear],
                                startPoint: .leading,
                                endPoint: .trailing
                            )
                            .frame(width: largura * 0.5)
                            .offset(x: -largura * 0.35 + CGFloat(fase) * largura * 1.45)
                        }
                        .mask(rotulo.foregroundStyle(Color.white))
                    }
            }
            .accessibilityLabel("Thinking")
        }
    }

    private func agentBubble(_ msg: ChatMessage) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(msg.text)
                .font(.system(size: 12, design: .rounded))
                .foregroundStyle(Aurora.texto2)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .frame(maxWidth: 420, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.white.opacity(0.045)))
                .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.07), lineWidth: 1))

            if !msg.itens.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(msg.itens, id: \.self) { item in
                        let marcado = msg.itensUsados.contains(item)
                        Button {
                            alternarItem(item, mensagem: msg.id)
                        } label: {
                            HStack(alignment: .top, spacing: 6) {
                                Image(systemName: marcado ? "checkmark" : "plus")
                                    .font(.system(size: 9, weight: .bold))
                                    .padding(.top, 2)
                                Text(item)
                                    .multilineTextAlignment(.leading)
                                    .fixedSize(horizontal: false, vertical: true)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            .font(.system(size: 11, design: .rounded))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 5)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(marcado ? Aurora.acento.opacity(0.14) : Color.white.opacity(0.04)))
                            .foregroundStyle(marcado ? Aurora.acento : Aurora.texto2)
                        }
                        .buttonStyle(.plain)
                        .disabled(travaBase != nil)
                        .help(marcado ? "Tirar da ideia" : "Incluir na ideia")
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// A pergunta ficou sem resposta porque o app fechou. Nada é reenviado sozinho.
    private func semResposta(_ msg: ChatMessage) -> some View {
        HStack(spacing: 8) {
            Label("Sem resposta", systemImage: "exclamationmark.bubble")
                .fontePainel(11)
                .foregroundStyle(Aurora.ambar)
            if ideia.podeReenviar(msg) {
                Button("Enviar de novo") { reenviar(msg.id) }
                    .buttonStyle(EstiloBotaoSecundario(compacto: true))
                    .disabled(travaBase != nil)
                    .help(travaBase ?? "")
            }
        }
    }

    private func userBubble(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 12, design: .rounded))
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Aurora.azul.opacity(0.18)))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(Aurora.azul.opacity(0.25), lineWidth: 1))
            .foregroundStyle(Aurora.texto)
            .frame(maxWidth: 360, alignment: .trailing)
    }

    /// `texto` pronto (atalho). `nil` lê o campo do chat. A idéia vai no prompt, não no balão.
    /// O norte do projeto está ativo e vai na conversa: a lente que depende dele aparece.
    private var norteNaConversa: Bool {
        NorteProjeto.ativoNoBrainstorm(norte: contexto.norte, projetoID: projetoAtual?.projetoID,
                                       conferencia: sessao.norteConferido)
    }

    /// `lente`: o balão mostra o rótulo dela no idioma da tela; o agente recebe o pedido em português.
    private func enviar(texto: String?, lente: LenteBrainstorm? = nil) {
        guard travaBase == nil, let id = sessao.aberta else { return }
        let mostrado = (texto ?? ideia.rascunho).trimmingCharacters(in: .whitespacesAndNewlines)
        let pergunta = ideias.mudar(id) { i -> UUID? in
            let p = i.perguntar(mostrado, original: lente?.rotulo)
            if p != nil { i.rascunho = "" }
            return p
        } ?? nil
        if let pergunta { buscarResposta(de: id, pergunta: pergunta) }
    }

    private func reenviar(_ pergunta: UUID) {
        guard travaBase == nil, let id = sessao.aberta,
              ideias.mudar(id, { $0.reperguntar(pergunta) }) == true else { return }
        buscarResposta(de: id, pergunta: pergunta)
    }

    /// A resposta volta para `id`, a ideia que perguntou, seja qual for a que estiver aberta.
    private func buscarResposta(de id: UUID, pergunta: UUID) {
        guard let i = ideias.ideia(id), let mensagem = i.mensagens.first(where: { $0.id == pergunta }) else { return }
        let historias = i.quadro.cards.map { "\($0.title) [\($0.esforco.rawValue)/\($0.lane)]" }
        let contexto = self.contexto
        Task {
            let resp: String
            var faltaLogin = false
            do {
                resp = try await AgenteBrainstorm.responder(
                    id: id, mensagem: mensagem.pedidoAoAgente,
                    ideia: i.ideia.trimmingCharacters(in: .whitespacesAndNewlines), historias: historias,
                    historico: [SessaoBrainstorm.mensagemInicial] + i.mensagens, contexto: contexto)
            } catch {
                resp = error.localizedDescription
                faltaLogin = FalhaBrainstorm.ehFaltaDeLogin(error)
            }
            await MainActor.run { [faltaLogin] in
                sessao.precisaLogin = faltaLogin
                let fala = BrainstormCLI.separarItens(resp)
                let visivel = fala.texto.isEmpty
                    ? (fala.itens.isEmpty ? resp : String(localized: "Marque com + o que entra na ideia."))
                    : fala.texto
                ideias.mudar(id) { $0.responder(pergunta, texto: visivel, itens: fala.itens) }
            }
        }
    }

    /// O + marca ou desmarca. A ideia só muda em Gerar ideia.
    private func alternarItem(_ item: String, mensagem id: UUID) {
        sessao.mudar { i in
            guard let n = i.mensagens.firstIndex(where: { $0.id == id }) else { return }
            if i.mensagens[n].itensUsados.remove(item) == nil { i.mensagens[n].itensUsados.insert(item) }
        }
    }

    private var itensSelecionados: [String] {
        var vistos = Set<String>()
        var lista: [String] = []
        for msg in ideia.mensagens {
            for item in msg.itens where msg.itensUsados.contains(item) && vistos.insert(item).inserted {
                lista.append(item)
            }
        }
        return lista
    }

    private var itensNovos: [String] {
        itensSelecionados.filter { !ideia.itensNaIdeia.contains($0) }
    }

    private func textoConversa(_ faixa: ArraySlice<ChatMessage>) -> String {
        faixa.map { "\($0.isAgent ? "Agente" : "Pessoa"): \($0.paraAgente)" }.joined(separator: "\n")
    }

    private var travaIdeia: String? {
        TravaBrainstorm.gerarIdeia(temNovidade: temNovidade, reescrevendo: ideia.reescrevendo,
                                   respondendo: ideia.respondendo, base: travaBase)
    }

    private var temNovidade: Bool {
        let inicio = min(ideia.mensagensNaIdeia, ideia.mensagens.count)
        let nova = textoConversa(ideia.mensagens[inicio...])
        return !nova.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !itensNovos.isEmpty
    }

    /// Reúne a conversa nova e os itens marcados num esboço. O que já está na caixa permanece e o resto acrescenta.
    private func gerarIdeia() {
        guard travaIdeia == nil, let id = sessao.aberta else { return }
        let fim = ideia.mensagens.count
        let conversa = textoConversa(ideia.mensagens[min(ideia.mensagensNaIdeia, fim)..<fim])
        let novos = itensNovos
        let base = ideia.ideia
        ideias.mudar(id) { $0.reescrevendo = true }
        let contexto = self.contexto
        Task {
            let resultado: Result<String, Error>
            do {
                resultado = .success(try await AgenteBrainstorm.reescrever(
                    id: id, ideia: base, conversa: conversa, itens: novos, contexto: contexto))
            } catch {
                resultado = .failure(error)
            }
            await MainActor.run {
                switch resultado {
                case .success(let texto):
                    ideias.mudar(id) { i in
                        switch i.receberIdeia(texto, base: base, ate: fim, itens: novos) {
                        case .vazia: i.status = String(localized: "O agente não devolveu a ideia")
                        case .editadaNoMeio:
                            i.status = String(localized: "A ideia foi editada durante a geração; mantive o seu texto")
                        case .trocada:
                            i.status = base.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                ? String(localized: "Esboço da ideia")
                                : String(localized: "Ideia acrescentada")
                            sessao.agenteTrocouOTexto(de: id)
                        }
                    }
                case .failure(let error):
                    sessao.precisaLogin = FalhaBrainstorm.ehFaltaDeLogin(error)
                    ideias.mudar(id) {
                        $0.reescrevendo = false
                        $0.status = error.localizedDescription
                    }
                }
            }
        }
    }

    // MARK: - Gerar

    private var gerarBar: some View {
        let gerando = fase == .gerando
        return Button { generateStories() } label: {
            HStack(spacing: 7) {
                if gerando { ProgressView().controlSize(.small) }
                Text(gerando ? "Gerando histórias…" : "Gerar histórias")
            }
        }
        .buttonStyle(EstiloBotaoPrincipal())
        .disabled(travaHistorias != nil)
        .help(travaHistorias == nil ? "" : motivoDoCartao ?? "")
    }

    // MARK: - Histórias

    private var storiesSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                RotuloSecao(titulo: "Histórias", icone: "rectangle.stack", cor: Aurora.violeta)
                Text("\(stories.count)")
                    .font(.system(size: 9.5, weight: .bold, design: .rounded))
                    .monospacedDigit()
                    .foregroundStyle(Aurora.texto2)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 1.5)
                    .background(Capsule().fill(Color.white.opacity(0.08)))
                if !stories.isEmpty {
                    Text("\(stories.filter(\.approved).count) marcadas")
                        .font(.system(size: 10.5, design: .rounded))
                        .foregroundStyle(Aurora.verde)
                }
                Spacer()
                Button { novaHistoria() } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "plus").font(.system(size: 9, weight: .bold))
                        Text("Adicionar")
                    }
                    .opacity(travaCards == nil ? 1 : 0.55)
                }
                .buttonStyle(EstiloBotaoSecundario(compacto: true))
                .disabled(travaCards != nil)
                .help(travaCards ?? "")
            }

            Text("Cards no quadro. Clique para editar. Esforço e lane são as etiquetas do Linear.")
                .font(.system(size: 11, design: .rounded))
                .foregroundStyle(Aurora.mudo)

            if stories.isEmpty {
                VStack(spacing: 10) {
                    Image(systemName: "rectangle.stack.badge.plus")
                        .font(.system(size: 22, weight: .light))
                        .foregroundStyle(Aurora.apagado)
                    Text("Nenhuma história ainda")
                        .font(.system(size: 13, weight: .semibold, design: .rounded))
                        .foregroundStyle(Aurora.texto2)
                    Text("Aceite itens no chat ou escreva a ideia, depois gere.")
                        .font(.system(size: 11, design: .rounded))
                        .foregroundStyle(Aurora.mudo)
                        .multilineTextAlignment(.center)
                }
                .padding(20)
                .frame(maxWidth: .infinity, minHeight: 132)
                .background(RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(Color.white.opacity(0.025)))
                .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.06), lineWidth: 1))
            } else {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 230), spacing: 10)], spacing: 10) {
                    ForEach(stories) { story in
                        if ideia.ehIncerto(story.id) { cardIncerto(story) } else { kanbanCard(story) }
                    }
                }
            }
        }
        .padding(14)
        .vidroAurora(raio: 16)
    }

    private func kanbanCard(_ story: UserStory) -> some View {
        ZStack(alignment: .topTrailing) {
            Button {
                sessao.abrirFolha(story)
            } label: {
                VStack(alignment: .leading, spacing: 8) {
                    Text(story.title)
                        .font(.system(size: 12.5, weight: .semibold, design: .rounded))
                        .foregroundStyle(Aurora.texto)
                        .multilineTextAlignment(.leading)
                        .lineLimit(2)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.trailing, 22)
                    Text(story.description)
                        .font(.system(size: 11, design: .rounded))
                        .foregroundStyle(Aurora.mudo)
                        .multilineTextAlignment(.leading)
                        .lineLimit(3)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    if !story.faltando(norteAtivo: norteNaConversa).isEmpty {
                        Text("Falta: \(story.faltando(norteAtivo: norteNaConversa).map(\.rotuloNaTela).joined(separator: ", "))")
                            .font(.system(size: 10, weight: .semibold, design: .rounded))
                            .foregroundStyle(Aurora.vermelho)
                    }
                    Spacer(minLength: 0)
                    HStack(spacing: 4) {
                        tag(text: "P\(story.priority)", destaque: false)
                        tag(text: "\(story.estimate) pts", destaque: false)
                        tag(text: story.esforco.rotuloTag, destaque: true)
                        tag(text: story.lane, destaque: true)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, minHeight: 132, alignment: .topLeading)
                .background(RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .fill(Color.white.opacity(story.approved ? 0.055 : 0.03)))
                .overlay(
                    RoundedRectangle(cornerRadius: 13, style: .continuous).stroke(
                        !story.faltando(norteAtivo: norteNaConversa).isEmpty ? Aurora.vermelho.opacity(0.55)
                            : (story.approved ? Aurora.verde.opacity(0.45)
                                                           : Color.white.opacity(0.07)),
                        lineWidth: 1)
                )
            }
            .buttonStyle(Pressionavel())
            .disabled(travaCards != nil || !ideia.podeMexer(story.id))
            .help(travaCards ?? "")

            Button {
                sessao.mudar { $0.marcar(story.id, !story.approved) }
            } label: {
                Image(systemName: story.approved ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(story.approved ? Aurora.verde : Aurora.apagado)
                    .font(.system(size: 15))
                    .padding(8)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .disabled(travaBase != nil || !ideia.podeMexer(story.id))
            .help(story.approved ? "Desmarcar card" : "Marcar para o Linear")
            .accessibilityLabel(story.approved ? "Desmarcar card" : "Marcar card")
        }
    }

    /// O envio foi interrompido ou a resposta não provou nada. Só a pessoa sabe se o card existe.
    private func cardIncerto(_ story: UserStory) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 8) {
                Label("Pode já estar no Linear", systemImage: "questionmark.circle")
                    .fontePainel(11, .semibold)
                    .foregroundStyle(Aurora.ambar)
                Text(story.title)
                    .font(.system(size: 12.5, weight: .semibold, design: .rounded))
                    .foregroundStyle(Aurora.texto)
                    .lineLimit(2)
                Text("Confira no Linear antes de enviar de novo.")
                    .fontePainel(11)
                    .foregroundStyle(Aurora.mudo)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 0)
            HStack(spacing: 6) {
                Button("Já está lá") { sessao.mudar { $0.resolverIncerto(story.id, jaEsta: true) } }
                    .help("Tira o card daqui. Ele já existe no Linear.")
                Button("Não está, liberar") { sessao.mudar { $0.resolverIncerto(story.id, jaEsta: false) } }
                    .help("O card volta ao normal, desmarcado. Enviar é outro clique.")
            }
            .buttonStyle(EstiloBotaoSecundario(compacto: true))
        }
        .padding(12)
        .frame(maxWidth: .infinity, minHeight: 132, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: 13, style: .continuous).fill(Aurora.ambar.opacity(0.06)))
        .overlay(RoundedRectangle(cornerRadius: 13, style: .continuous)
            .strokeBorder(Aurora.ambar.opacity(0.45), lineWidth: 1))
    }

    private func tag(text: String, destaque: Bool) -> some View {
        EtiquetaAurora(texto: text, cor: destaque ? Aurora.azul : Aurora.mudo)
    }

    // MARK: - Rodapé

    private var haMarcadas: Bool { stories.contains(where: \.approved) }
    /// Card marcado sem objetivo, aceite ou fora de escopo trava o «Aprovar» (decisão do dono).
    private var marcadasIncompletas: Int { stories.filter { $0.approved && !$0.faltando(norteAtivo: norteNaConversa).isEmpty }.count }

    private var travaAprovar: String? {
        TravaBrainstorm.aprovar(marcados: stories.filter(\.approved).count, incompletos: marcadasIncompletas,
                                fase: fase, outraEnviando: ideias.enviando.map { $0 != sessao.aberta } ?? false,
                                base: travaBase)
    }

    private var footerBar: some View {
        HStack(spacing: 8) {
            Button { insertApprovedIntoLinear() } label: {
                HStack(spacing: 5) {
                    Image(systemName: "arrow.up.right.square").font(.system(size: 10, weight: .semibold))
                    Text("Aprovar")
                }
            }
            .buttonStyle(EstiloBotaoPrincipal(compacto: true))
            .disabled(travaAprovar != nil)
            .help(travaAprovar ?? String(localized: "Cria os cards marcados no Linear."))
            Button { removerMarcadas() } label: {
                Text("Remover").foregroundStyle(Aurora.vermelho.opacity(0.9))
            }
            .buttonStyle(EstiloBotaoSecundario(compacto: true))
            .disabled(!haMarcadas || isGenerating || travaBase != nil)
            Button { sessao.mudar { $0.marcarTodas(true) } } label: {
                Text("Marcar todas")
            }
            .buttonStyle(EstiloBotaoSecundario(compacto: true))
            .disabled(stories.isEmpty || travaBase != nil)
            Button { sessao.mudar { $0.marcarTodas(false) } } label: {
                Text("Desmarcar todas")
            }
            .buttonStyle(EstiloBotaoSecundario(compacto: true))
            .disabled(!haMarcadas || travaBase != nil)
            Spacer(minLength: 8)
            if marcadasIncompletas > 0 {
                PilulaAurora(titulo: "\(marcadasIncompletas) incompleto(s)", cor: Aurora.vermelho, compacta: true)
            }
            VStack(alignment: .trailing, spacing: 2) { linhasDeStatus(motivo: travaAprovar) }
        }
        .padding(.horizontal, 22)
        .padding(.vertical, 10)
        .background(Color.black.opacity(0.22))
        .overlay(alignment: .top) { Rectangle().fill(Aurora.hair).frame(height: 1) }
    }

    // MARK: - Ações

    /// Com cards na tela, a primeira chamada só abre a confirmação.
    private func generateStories(confirmado: Bool = false) {
        guard travaHistorias == nil, let id = sessao.aberta else { return }
        let resumo = ideia.ideia.trimmingCharacters(in: .whitespacesAndNewlines)
        let etiquetas = Self.etiquetasDoProcesso()
        guard !etiquetas.isEmpty else {
            status = "Nenhuma lane com esforço no catálogo"
            return
        }
        guard let pedido = ideias.mudar(id, { $0.pedirGeracao(confirmado: confirmado) }) ?? nil else { return }
        status = travaHistorias ?? ""
        let contexto = self.contexto

        Task {
            let resultado: Result<[BrainstormCLI.HistoriaGerada], Error>
            do {
                let lista = try await AgenteBrainstorm.gerarHistorias(id: id, ideia: resumo, etiquetas: etiquetas,
                                                                      contexto: contexto)
                resultado = .success(lista)
            } catch {
                resultado = .failure(error)
            }
            await MainActor.run {
                // Trocar de repositório ou apagar a ideia no meio da geração: a resposta já não vale
                // e não mexe no quadro, no status, no chat nem numa geração nova.
                let cards = try? resultado.get().compactMap { Self.story(de: $0) }
                let desfecho = ideias.mudar(id) { $0.receberCards(pedido, cards, resumo: resumo) } ?? .descartada
                if desfecho == .descartada { return }
                switch resultado {
                case .success:
                    guard case .substituidos(let total) = desfecho else {
                        ideias.mudar(id) { $0.status = String(localized: "O agente não devolveu histórias da ideia") }
                        return
                    }
                    let semNorte = AgenteBrainstorm.repoDo(contexto).map {
                        CardBrainstorm.contexto(repo: $0, norte: contexto.norte).norte == nil
                    } ?? true
                    ideias.mudar(id) {
                        $0.status = semNorte
                            ? "\(total) histórias. Projeto sem norte: crie em Ajustes › Projetos."
                            : "\(total) histórias ancoradas no norte"
                        $0.mensagens.append(.doApp("Histórias da ideia, cada uma com esforço e lane do catálogo. Marque as que seguem."))
                    }
                case .failure(let error):
                    sessao.precisaLogin = FalhaBrainstorm.ehFaltaDeLogin(error)
                    ideias.mudar(id) { $0.status = error.localizedDescription }
                }
            }
        }
    }

    /// Lanes do painel que têm modelo para baixo, medio ou alto. Habilitadas, quando houver.
    private static func etiquetasDoProcesso() -> [BrainstormCLI.EtiquetaLane] {
        let pares = CatalogoAgentes.carregar().compactMap { agente -> (nome: String, esforcos: [String])? in
            guard agente.painel else { return nil }
            let es = BrainstormCLI.niveisEsforco.filter { agente.modelos[$0] != nil }
            guard !es.isEmpty else { return nil }
            return (agente.nome, es)
        }
        let hab = LanesHabilitadas.ler(stateDir: Configuracao.resolver().stateDir)
        return BrainstormCLI.etiquetas(lanes: pares, habilitadas: hab)
    }

    private static func story(de g: BrainstormCLI.HistoriaGerada) -> UserStory? {
        guard let esforco = EsforcoHistoria(rawValue: g.esforco) else { return nil }
        return UserStory(
            title: g.titulo,
            description: g.descricao,
            acceptanceCriteria: g.criterios,
            priority: g.prioridade,
            estimate: g.estimativa,
            esforco: esforco,
            lane: g.lane,
            approved: false,
            objetivo: g.objetivo,
            norteServido: g.norteServido,
            prova: g.prova,
            foraDeEscopo: g.foraDeEscopo,
            arquivos: g.arquivos,
            dependencias: g.dependencias)
    }

    private func novaHistoria() {
        sessao.abrirFolha(UserStory(
            title: "",
            description: "",
            acceptanceCriteria: [],
            priority: 3, estimate: 3,
            esforco: .medio, lane: lanes.first ?? "claude",
            approved: false))
    }

    private func removerMarcadas() {
        let sairam = sessao.mudar { $0.removerMarcadas() } ?? 0
        status = sairam == 0 ? "Nenhuma marcada" : "\(sairam) card(s) removidos"
    }

    /// Projeto, repositório e cards são os do clique; a ideia continua a mesma se a pessoa abrir outra.
    private func insertApprovedIntoLinear() {
        guard travaAprovar == nil, let id = sessao.aberta, let projeto = contexto.projeto else { return }
        let approved = stories.filter(\.approved)
        let projetoID = projeto.projetoID
        // Repositório escolhido: vira a etiqueta `repo:<slug>` do card (FRA-711).
        let slug = contexto.slug
        let onde = slug.isEmpty ? projeto.nome : "\(projeto.nome) · \(slug)"
        let norteAtivo = norteNaConversa

        guard ideias.iniciarEnvio(id) else { return }
        status = "Enviando \(approved.count) para \(onde)…"

        Task { @MainActor in
            let ids: IdsBrainstorm
            do {
                ids = try await Self.idsGarantidos(
                    projetoID: projetoID, lanes: Set(approved.map(\.lane)).sorted(),
                    repos: slug.isEmpty ? [] : [slug])
            } catch {
                ideias.terminarEnvio(id)
                ideias.mudar(id) { $0.status = "Falha no envio" }
                CentralAvisos.compartilhada.erro("Nada foi criado", error.localizedDescription)
                return
            }
            guard !ids.todo.isEmpty else {
                ideias.terminarEnvio(id)
                ideias.mudar(id) { $0.status = "Linear sem estado Todo" }
                CentralAvisos.compartilhada.erro("IDs do Linear incompletos",
                                                 "O time do projeto não tem o estado Todo. Confira as colunas no Linear.")
                return
            }
            let resumo = await EnvioDeCards.enviar(ideia: id, cards: approved.map(\.id), em: ideias) { s in
                // O card pode ter sido editado depois do clique.
                guard s.faltando(norteAtivo: norteAtivo).isEmpty else {
                    return .naoCriado(String(localized: "o card ficou incompleto"))
                }
                return await Self.criarCard(s, projetoID: projetoID, slug: slug, ids: ids)
            }
            contarEnvio(resumo, de: id, onde: onde)
        }
    }

    private func contarEnvio(_ r: ResumoEnvio, de id: UUID, onde: String) {
        var linhas = r.naoCriados.map { "\($0.titulo): \($0.motivo)" }
        if !r.incertos.isEmpty {
            linhas.append(String(localized: "Podem já estar no Linear:"))
            linhas += r.incertos.map { "\($0.titulo): \($0.motivo)" }
        }
        let parou = r.parou.map { String(localized: "O envio parou antes do fim: \($0)") }
        if let parou { linhas.append(parou) }
        let detalhe = linhas.joined(separator: "\n")
        let feitos = r.criados.count
        if feitos > 0 {
            let falhas = r.naoCriados.count + r.incertos.count
            ideias.mudar(id) {
                $0.status = parou ?? (falhas == 0 ? "\(feitos) cards no Linear · \(onde)"
                    : "\(feitos) ok, \(falhas) falha(s) · \(onde)")
            }
            if parou == nil {
                CentralAvisos.compartilhada.ok("\(feitos) card(s) no Linear", detalhe.isEmpty ? "Projeto: \(onde)" : detalhe)
            } else {
                CentralAvisos.compartilhada.erro("\(feitos) card(s) no Linear", detalhe)
            }
        } else if !linhas.isEmpty {
            ideias.mudar(id) { $0.status = "Falha no envio" }
            CentralAvisos.compartilhada.erro(
                r.incertos.isEmpty ? "Nada foi criado" : String(localized: "O Linear não confirmou os cards"), detalhe)
        } else {
            ideias.mudar(id) { $0.status = nil }
        }
    }

    // MARK: - Linear / proxy

    private struct IdsBrainstorm {
        var todo: String
        /// Time do projeto: o `issueCreate` do Linear exige um time.
        var time: String
        var esforco: [String: String]
        var lanes: [String: String]
        /// Id da etiqueta `repo:<slug>` por slug (FRA-711).
        var repos: [String: String]
    }

    /// IDs do estado Todo, do esforço e das lanes, mais o time do projeto. Usa a mesma regra do
    /// dispatcher (`linear_ids.garantir`): cache do projeto, depois a API pelo nome, e cria o que
    /// não existir. Antes o app lia só o cache: uma lane sem id (ou um projeto novo, sem cache)
    /// fazia o envio inteiro parar em «Falha no envio».
    private nonisolated static func idsGarantidos(projetoID: String, lanes: [String],
                                      repos: [String] = []) async throws -> IdsBrainstorm {
        let pasta = try pastaDoProxy()
        let payload = try JSONSerialization.data(withJSONObject: ["projeto": projetoID, "lanes": lanes,
                                                                  "repos": repos])
        guard let payloadTexto = String(data: payload, encoding: .utf8) else {
            throw ErroLinear.resposta("JSON inválido")
        }
        let script = """
        import sys, json
        sys.path.insert(0, sys.argv[1])
        import linear_ids, proxy_linear, config
        try:
            pedido = json.loads(sys.argv[2])
            projeto = pedido.get("projeto") or ""
            dono = config.obter("linear.owner_label", "needs:dono") or "needs:dono"
            ids = linear_ids.garantir(config.obter, proxy_linear.executar_consulta, dono=dono,
                                      lanes=pedido.get("lanes") or [], repos=pedido.get("repos") or [],
                                      project_id=projeto)
            time = linear_ids.time_do_projeto(proxy_linear.executar_consulta, projeto)
            print(json.dumps({"ok": True, "time": time, "ids": ids}, ensure_ascii=False))
        except Exception as e:
            print(json.dumps({"ok": False, "erro": str(e)}, ensure_ascii=False))
            sys.exit(1)
        """
        let obj = try executarPython(script, pasta: pasta, argumento: payloadTexto)
        guard let raiz = obj["ids"] as? [String: Any] else {
            throw ErroLinear.resposta("resposta sem os ids do Linear")
        }
        let estados = raiz["estados"] as? [String: Any] ?? [:]
        return IdsBrainstorm(todo: (estados["todo"] as? String) ?? "",
                             time: (obj["time"] as? String) ?? "",
                             esforco: raiz["esforco"] as? [String: String] ?? [:],
                             lanes: raiz["lanes"] as? [String: String] ?? [:],
                             repos: raiz["repos"] as? [String: String] ?? [:])
    }

    private nonisolated static func criarCard(_ s: UserStory, projetoID: String, slug: String,
                                              ids: IdsBrainstorm) async -> ResultadoEnvio {
        var labelIds: [String] = []
        if let e = ids.esforco[s.esforco.rawValue] { labelIds.append(e) }
        if let l = ids.lanes[s.lane] { labelIds.append(l) }
        if labelIds.count < 2 { return .naoCriado("faltam IDs de \(s.esforco.rawValue)/\(s.lane)") }
        if !slug.isEmpty {
            // Sem a etiqueta o card cairia no repositório principal: melhor não criar.
            guard let repoID = ids.repos[slug] else {
                return .naoCriado("a etiqueta repo:\(slug) não existe no Linear")
            }
            labelIds.append(repoID)
        }
        return await criarIssue(input: [
            "title": s.title,
            "description": s.descricaoLinear,
            "projectId": projetoID,
            "teamId": ids.time,
            "stateId": ids.todo,
            "priority": min(max(s.priority, 1), 4),
            "estimate": s.estimate,
            "labelIds": labelIds,
        ])
    }

    private nonisolated static func criarIssue(input: [String: Any]) async -> ResultadoEnvio {
        do {
            return .de(resposta: try await pedirProxy(op: "criar_issue", variaveis: ["input": input]))
        } catch ErroLinear.resposta(let motivo) {
            return .de(erro: motivo)
        } catch {
            // Só o início do processo falha com outro tipo de erro: o pedido não saiu.
            return .naoCriado(error.localizedDescription)
        }
    }

    private nonisolated static func pedirProxy(op: String, variaveis: [String: Any]) async throws -> [String: Any] {
        let pasta = try pastaDoProxy()
        let payload = try JSONSerialization.data(withJSONObject: ["op": op, "variaveis": variaveis])
        guard let payloadTexto = String(data: payload, encoding: .utf8) else {
            throw ErroLinear.resposta("JSON inválido")
        }

        let script = """
        import sys, json
        sys.path.insert(0, sys.argv[1])
        from proxy_linear import pedir, ErroProxy
        try:
            pedido = json.loads(sys.argv[2])
            data = pedir(pedido["op"], pedido.get("variaveis") or {})
            print(json.dumps({"ok": True, "data": data}, ensure_ascii=False))
        except ErroProxy as e:
            print(json.dumps({"ok": False, "erro": str(e)}, ensure_ascii=False))
            sys.exit(2)
        except Exception as e:
            print(json.dumps({"ok": False, "erro": str(e)}, ensure_ascii=False))
            sys.exit(1)
        """

        let obj = try executarPython(script, pasta: pasta, argumento: payloadTexto)
        guard let data = obj["data"] as? [String: Any] else {
            throw ErroLinear.resposta("resposta do proxy sem data")
        }
        return data
    }

    /// Pasta com os módulos do plano de controle (`proxy_linear.py` é o marcador).
    private nonisolated static func pastaDoProxy() throws -> URL {
        let candidatos: [URL] = [
            ScriptsDoBundle.modulosAssinados(),
            Bundle.main.resourceURL?.appendingPathComponent("controle/gasto_lanes"),
            URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Developer/tuttidash/gasto_lanes"),
            URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("gasto_lanes"),
        ].compactMap { $0 }
        guard let pasta = candidatos.first(where: {
            FileManager.default.isReadableFile(atPath: $0.appendingPathComponent("proxy_linear.py").path)
        }) else {
            throw ErroLinear.resposta("proxy_linear.py não encontrado no bundle")
        }
        return pasta
    }

    /// Roda um script Python com a pasta dos módulos e um JSON de argumento. O script devolve
    /// `{"ok": true, ...}` ou `{"ok": false, "erro": "..."}` — o erro vai para a tela.
    private nonisolated static func executarPython(_ script: String, pasta: URL, argumento: String) throws -> [String: Any] {
        let processo = Process()
        processo.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        processo.arguments = ["-c", script, pasta.path, argumento]
        let pipe = Pipe()
        processo.standardOutput = pipe
        processo.standardError = pipe
        try processo.run()
        processo.waitUntilExit()
        let dados = pipe.fileHandleForReading.readDataToEndOfFile()
        let obj = (try? JSONSerialization.jsonObject(with: dados)) as? [String: Any]
        if processo.terminationStatus != 0 || obj?["ok"] as? Bool != true {
            let msg = (obj?["erro"] as? String) ?? String(data: dados, encoding: .utf8) ?? "falha no proxy"
            throw ErroLinear.resposta(msg)
        }
        return obj ?? [:]
    }
}

// MARK: - Agente

/// Lane preferida do revisor (`revisores.pr.lane`), só leitura.
/// A primeira resposta abre uma sessão; a seguinte retoma essa sessão.
/// Sem login no Claude, o OpenCode responde e a pergunta seguinte não espera o Claude de novo.
enum AgenteBrainstorm {
    typealias Falha = FalhaBrainstorm

    private static let trava = NSLock()
    /// Por ideia e papel: duas ideias do mesmo projeto não dividem conversa. Só com a `trava`.
    private static var sessoes = SessoesAgente()
    /// Se o Claude entra nas próximas perguntas. Só se lê e muda com a `trava`.
    private static var presencaClaude = PresencaClaude()

    /// Pasta do contexto: o repositório escolhido, senão o principal do projeto.
    /// `nil` = contexto sem pasta, ou pasta que não existe neste Mac.
    static func repoDo(_ contexto: ContextoBrainstorm) -> URL? {
        let cru = contexto.repo.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cru.isEmpty else { return nil }
        let caminho = (cru as NSString).expandingTildeInPath
        var dir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: caminho, isDirectory: &dir), dir.boolValue else {
            return nil
        }
        return URL(fileURLWithPath: caminho, isDirectory: true)
    }

    /// Ideia apagada: a sessão dela não serve a mais ninguém.
    static func esquecer(ideia: UUID) {
        trava.lock()
        defer { trava.unlock() }
        sessoes.esquecer(ideia: ideia)
    }

    static func responder(id: UUID, mensagem: String, ideia: String, historias: [String],
                          historico: [ChatMessage], contexto: ContextoBrainstorm) async throws -> String {
        guard let repo = repoDo(contexto) else { throw Falha.semRepo }
        let fala = historico.map { (agente: $0.isAgent, texto: $0.paraAgente) }
        let curto = BrainstormCLI.prompt(mensagem: mensagem, ideia: ideia, historias: historias,
                                          historico: fala, retomando: true)
        let preferida = cliPreferido()
        let norteDoProjeto = contexto.norte
        return try await withCheckedThrowingContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                // O norte é o mesmo que os cards recebem (§1 a §4 da origin/main): quem critica a
                // ideia vê a régua que vai julgar o card. A leitura chama o git, fora da tela.
                let norte = norteDoProjeto.isEmpty
                    ? nil : CardBrainstorm.contexto(repo: repo, norte: norteDoProjeto).norte
                let completo = BrainstormCLI.prompt(mensagem: mensagem, ideia: ideia, historias: historias,
                                                     historico: fala, retomando: false, norte: norte)
                do {
                    cont.resume(returning: try responderSync(repo: repo, preferida: preferida,
                                                              completo: completo, curto: curto,
                                                              papel: .conversa, id: id))
                } catch {
                    cont.resume(throwing: error)
                }
            }
        }
    }

    /// Agente à parte: só reescreve a idéia. A sessão dele não é a do chat.
    static func reescrever(id: UUID, ideia: String, conversa: String, itens: [String],
                           contexto: ContextoBrainstorm) async throws -> String {
        guard let repo = repoDo(contexto) else { throw Falha.semRepo }
        let pedido = BrainstormCLI.promptReescrita(ideia: ideia, conversa: conversa, itens: itens)
        let preferida = cliPreferido()
        return try await withCheckedThrowingContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                do {
                    let bruto = try responderSync(repo: repo, preferida: preferida,
                                                   completo: pedido, curto: pedido,
                                                   papel: .reescrita, id: id)
                    cont.resume(returning: BrainstormCLI.textoReescrito(bruto))
                } catch {
                    cont.resume(throwing: error)
                }
            }
        }
    }

    /// Agente à parte: quebra a idéia em histórias e só aceita pares lane/esforço do catálogo.
    /// O norte e o mapa são os do projeto do contexto.
    static func gerarHistorias(id: UUID, ideia: String, etiquetas: [BrainstormCLI.EtiquetaLane],
                               contexto: ContextoBrainstorm) async throws -> [BrainstormCLI.HistoriaGerada] {
        guard let repo = repoDo(contexto) else { throw Falha.semRepo }
        let ctx = CardBrainstorm.contexto(repo: repo, norte: contexto.norte)
        let pedido = BrainstormCLI.promptHistorias(ideia: ideia, etiquetas: etiquetas, norte: ctx.norte, mapa: ctx.mapa)
        let preferida = cliPreferido()
        return try await withCheckedThrowingContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                do {
                    let bruto = try responderSync(repo: repo, preferida: preferida,
                                                   completo: pedido, curto: pedido,
                                                   papel: .historias, id: id)
                    cont.resume(returning: BrainstormCLI.historias(de: bruto, etiquetas: etiquetas))
                } catch {
                    cont.resume(throwing: error)
                }
            }
        }
    }

    /// Rascunho do norte no wizard de projeto. Lê o repositório do próprio projeto (não o do
    /// Brainstorm). Sem conta, o wizard oferece login, Ollama ou
    /// escrever à mão. Resposta sem nenhuma seção reconhecida vira `Falha.vazio`.
    static func rascunharNorte(nome: String, repo: URL, respostas: String,
                               ideia: String = "") async throws -> NorteRascunho.Rascunho {
        let leitura = NorteRascunho.lerRepositorio(repo)
        let pedido = NorteRascunho.prompt(nome: nome, leitura: leitura, respostas: respostas, ideia: ideia)
        let preferida = cliPreferido()
        return try await withCheckedThrowingContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                do {
                    let bruto = try responderSync(repo: repo, preferida: preferida, completo: pedido, curto: pedido,
                                                  papel: .norte)
                    guard let r = NorteRascunho.ler(bruto) else { throw Falha.vazio }
                    cont.resume(returning: r)
                } catch {
                    cont.resume(throwing: error)
                }
            }
        }
    }

    /// `Falha.semLogin`: nenhum CLI do Brainstorm tem conta configurada.
    static func ehFaltaDeConta(_ erro: Error) -> Bool { FalhaBrainstorm.ehFaltaDeLogin(erro) }

    /// Uma resposta, um CLI. O outro só entra se o primeiro não tem sessão ou recusou
    /// o comando. Erro depois de rodar não dispara outro agente.
    private static func responderSync(repo: URL, preferida: String, completo: String, curto: String,
                                      papel: BrainstormCLI.Papel, id: UUID? = nil) throws -> String {
        let foto = lerMemoria(repo: repo.path, papel: papel, id: id)
        let ordem = BrainstormCLI.fila(preferida: preferida, escolhida: foto.cli, claudeFora: foto.claudeFora)
        var ultima: Error = Falha.semClaude
        var pediuLogin = false
        var encerrar = false
        for cli in ordem {
            guard let bin = binario(cli) else { continue }
            if cli == "claude", foto.cli != "claude", claudeDeslogado(bin) {
                marcarClaudeFora { $0.faltouLogin() }
                pediuLogin = true
                ultima = Falha.semLogin
                continue
            }
            let sessao = foto.cli == cli ? foto.sessao : nil
            do {
                return try umaVez(cli: cli, bin: bin, repo: repo,
                                  prompt: sessao == nil ? completo : curto, sessao: sessao, papel: papel, id: id)
            } catch {
                switch classificar(error, tinhaSessao: sessao != nil) {
                case .recomecar:
                    do {
                        return try umaVez(cli: cli, bin: bin, repo: repo, prompt: completo, sessao: nil, papel: papel, id: id)
                    } catch {
                        ultima = error
                        if ehSemLogin(error) {
                            pediuLogin = true
                            if cli == "claude" { marcarClaudeFora { $0.faltouLogin() } }
                            continue
                        }
                        encerrar = true
                    }
                case .proximo:
                    ultima = error
                    if ehSemLogin(error) {
                        pediuLogin = true
                        if cli == "claude" { marcarClaudeFora { $0.faltouLogin() } }
                    } else if cli == "claude", BrainstormCLI.flagDesconhecida(texto(de: error)) {
                        marcarClaudeFora { $0.comandoRecusado() }
                    }
                case .parar:
                    ultima = error
                    encerrar = true
                }
            }
            if encerrar { break }
        }
        throw pediuLogin ? Falha.semLogin : ultima
    }

    private static func umaVez(cli: String, bin: String, repo: URL, prompt: String, sessao: String?,
                               papel: BrainstormCLI.Papel, id conversa: UUID?) throws -> String {
        let saida = try executar(cli: cli, bin: bin, repo: repo, prompt: prompt, sessao: sessao, papel: papel)
        let id = BrainstormCLI.sessaoUtil(saida.sessao) ?? BrainstormCLI.sessaoUtil(sessao)
        lembrar(repo: repo.path, cli: cli, sessao: id, papel: papel, id: conversa)
        return saida.texto
    }

    private static func cliPreferido() -> String {
        let arquivo = Configuracao.lerArquivo()
        let nome = (Configuracao.valor("revisores.pr.lane", em: arquivo) as? String) ?? "claude"
        let agente = CatalogoAgentes.carregar().first { $0.nome == nome }
        let cli = agente?.cli?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return cli.isEmpty ? nome : cli
    }

    /// Só o clique da pessoa chama. Abre o Terminal num `.command`. Não usa AppleScript: o app não tem permissão para controlar o Terminal.
    /// O Claude volta à fila aqui, para valer em toda tela que oferece o login.
    static func abrirLogin() {
        trava.lock()
        presencaClaude.pedirLogin()
        trava.unlock()
        let claude = caminhoClaude()
        let script = """
        #!/bin/bash
        export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
        clear
        echo "Login do Claude para o Brainstorm"
        echo "O navegador abre em seguida. Quando acabar, volte ao TuttiDash e envie de novo."
        echo
        exec "\(claude)" auth login --claudeai
        """
        let url = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            .appendingPathComponent("TuttiDash-login-claude.command")
        do {
            try script.write(to: url, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
            NSWorkspace.shared.open(url)
        } catch {
            NSWorkspace.shared.open(URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app"))
        }
    }

    private static func caminhoClaude() -> String {
        binario("claude") ?? "\(NSHomeDirectory())/.local/bin/claude"
    }

    private static func binario(_ nome: String) -> String? {
        var dirs = ["\(NSHomeDirectory())/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]
        let path = ProcessInfo.processInfo.environment["PATH"] ?? ""
        dirs.append(contentsOf: path.split(separator: ":").map(String.init))
        for dir in dirs {
            let candidato = (dir as NSString).appendingPathComponent(nome)
            if FileManager.default.isExecutableFile(atPath: candidato) { return candidato }
        }
        return nil
    }

    private static func semSessao(_ texto: String) -> Bool {
        let l = texto.lowercased()
        let marcas = ["not logged in", "please run /login", "unauthorized", "not authenticated",
                      "authentication required", "login required", "run /connect", "no credentials"]
        return marcas.contains { l.contains($0) }
    }

    private static func executar(cli: String, bin: String, repo: URL, prompt: String,
                                 sessao: String?, papel: BrainstormCLI.Papel) throws -> BrainstormCLI.Saida {
        let saidaCodex = cli == "codex"
            ? FileManager.default.temporaryDirectory.appendingPathComponent("brainstorm-codex-\(UUID().uuidString).txt")
            : nil
        defer { if let saidaCodex { try? FileManager.default.removeItem(at: saidaCodex) } }
        guard let chamada = BrainstormCLI.chamada(cli: cli, prompt: prompt, sessao: sessao,
                                                   saidaCodex: saidaCodex?.path, papel: papel) else {
            throw Falha.saida(127, "CLI \(cli) sem modo só leitura no brainstorm")
        }
        let processo = Process()
        processo.executableURL = URL(fileURLWithPath: bin)
        processo.currentDirectoryURL = repo
        processo.arguments = chamada.argumentos
        var ambiente = ProcessInfo.processInfo.environment
        let prefixo = "\(NSHomeDirectory())/.local/bin:/opt/homebrew/bin:/usr/local/bin"
        ambiente["PATH"] = prefixo + ":" + (ambiente["PATH"] ?? "")
        processo.environment = ambiente
        let entrada = Pipe()
        let saida = Pipe()
        let erros = Pipe()
        processo.standardInput = entrada
        processo.standardOutput = saida
        processo.standardError = erros
        try processo.run()
        let grupo = DispatchGroup()
        var dados = Data()
        var dadosErro = Data()
        grupo.enter()
        DispatchQueue.global(qos: .utility).async {
            dados = saida.fileHandleForReading.readDataToEndOfFile()
            grupo.leave()
        }
        grupo.enter()
        DispatchQueue.global(qos: .utility).async {
            dadosErro = erros.fileHandleForReading.readDataToEndOfFile()
            grupo.leave()
        }
        if let corpo = chamada.stdin?.data(using: .utf8) {
            entrada.fileHandleForWriting.write(corpo)
        }
        try? entrada.fileHandleForWriting.close()
        processo.waitUntilExit()
        grupo.wait()
        let bruto = String(data: dados, encoding: .utf8) ?? ""
        var lido = BrainstormCLI.interpretar(cli: cli, saida: bruto)
        if let saidaCodex, let gravado = try? String(contentsOf: saidaCodex, encoding: .utf8) {
            let limpo = gravado.trimmingCharacters(in: .whitespacesAndNewlines)
            if !limpo.isEmpty {
                lido.texto = limpo
                lido.erro = false
            }
        }
        let erro = String(data: dadosErro, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let combinado = [lido.texto, erro].filter { !$0.isEmpty }.joined(separator: "\n")
        if processo.terminationStatus != 0 || lido.erro || semSessao(combinado) {
            if semSessao(combinado) { throw Falha.semLogin }
            throw Falha.saida(processo.terminationStatus, combinado.isEmpty ? "sem saída" : combinado)
        }
        if lido.texto.isEmpty { throw Falha.vazio }
        return lido
    }

    /// true só quando o status deixa claro que não há sessão. Timeout ou saída ambígua não pula o Claude.
    private static func claudeDeslogado(_ bin: String) -> Bool {
        let processo = Process()
        processo.executableURL = URL(fileURLWithPath: bin)
        processo.arguments = ["auth", "status"]
        let pipe = Pipe()
        processo.standardOutput = pipe
        processo.standardError = pipe
        processo.standardInput = FileHandle.nullDevice
        guard (try? processo.run()) != nil else { return false }
        let grupo = DispatchGroup()
        grupo.enter()
        var dados = Data()
        DispatchQueue.global(qos: .utility).async {
            dados = pipe.fileHandleForReading.readDataToEndOfFile()
            grupo.leave()
        }
        if grupo.wait(timeout: .now() + 4) == .timedOut {
            if processo.isRunning { processo.terminate() }
            grupo.wait()
            return false
        }
        if processo.isRunning { processo.waitUntilExit() }
        guard processo.terminationStatus != 0 else { return false }
        let texto = String(data: dados, encoding: .utf8) ?? ""
        let compacto = texto.lowercased().replacingOccurrences(of: " ", with: "")
        return semSessao(texto) || compacto.contains("\"loggedin\":false")
    }

    private static func lerMemoria(repo: String, papel: BrainstormCLI.Papel,
                                   id: UUID?) -> (cli: String?, sessao: String?, claudeFora: Bool) {
        trava.lock()
        defer { trava.unlock() }
        let guardada = id.flatMap { sessoes.ler(ideia: $0, papel: papel, pasta: repo) }
        return (guardada?.cli, guardada?.sessao, presencaClaude.fora)
    }

    private static func lembrar(repo: String, cli: String, sessao: String?, papel: BrainstormCLI.Papel, id: UUID?) {
        trava.lock()
        defer { trava.unlock() }
        if cli == "claude" { presencaClaude.respondeu() }
        if let id { sessoes.lembrar(ideia: id, papel: papel, pasta: repo, cli: cli, sessao: sessao) }
    }

    /// Claude sem login ou comando recusado: a sessão guardada dele não serve mais.
    private static func marcarClaudeFora(_ motivo: (inout PresencaClaude) -> Void) {
        trava.lock()
        defer { trava.unlock() }
        motivo(&presencaClaude)
        sessoes.esquecerClaude()
    }

    private static func ehSemLogin(_ erro: Error) -> Bool {
        if let falha = erro as? Falha, case .semLogin = falha { return true }
        return semSessao(texto(de: erro))
    }

    private static func texto(de erro: Error) -> String {
        if let falha = erro as? Falha, case .saida(_, let detalhe) = falha { return detalhe }
        return erro.localizedDescription
    }

    private static func classificar(_ erro: Error, tinhaSessao: Bool) -> BrainstormCLI.Seguinte {
        guard let falha = erro as? Falha else {
            let descricao = erro.localizedDescription
            return BrainstormCLI.seguinte(texto: descricao, codigo: nil,
                                           semLogin: semSessao(descricao), tinhaSessao: tinhaSessao)
        }
        switch falha {
        case .semLogin:
            return .proximo
        case .saida(let codigo, let detalhe):
            return BrainstormCLI.seguinte(texto: detalhe, codigo: codigo,
                                           semLogin: semSessao(detalhe), tinhaSessao: tinhaSessao)
        case .vazio, .semRepo, .semClaude:
            return .parar
        }
    }
}

// MARK: - Desfazer

/// Entrega ao binding o texto que Desfazer e Refazer puseram no `TextEditor` da frente.
///
/// O campo do AppKit só avisa o SwiftUI dessa mudança com o foco nele e a janela na frente. Com o
/// foco em outro lugar, ⌘Z muda a caixa mesmo assim, e o texto da tela não seria o salvo.
private struct AvisaODesfazer: NSViewRepresentable {
    @Binding var texto: String

    func makeNSView(context: Context) -> Marca { Marca() }

    func updateNSView(_ marca: Marca, context: Context) {
        marca.entregar = { if texto != $0 { texto = $0 } }
    }

    /// Fica atrás do campo, do mesmo tamanho: é como o acha entre os outros da página.
    final class Marca: NSView {
        var entregar: (String) -> Void = { _ in }
        private var antes: (campo: NSTextView, texto: String)?

        init() {
            super.init(frame: .zero)
            let central = NotificationCenter.default
            for nome in [Notification.Name.NSUndoManagerWillUndoChange, .NSUndoManagerWillRedoChange] {
                central.addObserver(self, selector: #selector(vaiMudar), name: nome, object: nil)
            }
            for nome in [Notification.Name.NSUndoManagerDidUndoChange, .NSUndoManagerDidRedoChange] {
                central.addObserver(self, selector: #selector(mudou), name: nome, object: nil)
            }
        }

        @available(*, unavailable)
        required init?(coder: NSCoder) { fatalError("sem storyboard") }

        @objc private func vaiMudar(_ aviso: Notification) { antes = campo(de: aviso).map { ($0, $0.string) } }

        /// Só o que este desfazer mudou: o gerenciador é da janela inteira.
        @objc private func mudou(_ aviso: Notification) {
            defer { antes = nil }
            guard let antes, (aviso.object as? UndoManager) === undoManager, antes.campo.string != antes.texto else { return }
            entregar(antes.campo.string)
        }

        private func campo(de aviso: Notification) -> NSTextView? {
            guard let gerente = aviso.object as? UndoManager, gerente === undoManager else { return nil }
            func campos(_ v: NSView) -> [NSTextView] {
                if let t = v as? NSTextView { return t.isFieldEditor ? [] : [t] }
                return v.subviews.flatMap(campos)
            }
            let todos = window?.contentView.map(campos) ?? []
            let molduras = todos.map { t in
                let moldura: NSView = t.enclosingScrollView ?? t
                return moldura.convert(moldura.bounds, to: nil)
            }
            return CampoDaMarca.indice(marca: convert(bounds, to: nil), molduras: molduras).map { todos[$0] }
        }
    }
}

// MARK: - Edição

struct EditStorySheet: View {
    var story: UserStory
    var lanes: [String]
    var criando: Bool
    /// O projeto tem norte ativo: «Norte servido» passa a ser obrigatório.
    var norteAtivo: Bool = false
    /// `nil` = cancelou; valor = salvou.
    var onSave: (UserStory?) -> Void
    var onRemove: () -> Void

    @State private var title: String
    @State private var description: String
    @State private var acText: String
    @State private var priority: Int
    @State private var estimate: Int
    @State private var esforco: EsforcoHistoria
    @State private var lane: String
    @State private var objetivo: String
    @State private var norte: String
    @State private var prova: String
    @State private var foraText: String
    @State private var arquivosText: String
    @State private var dependeText: String

    init(story: UserStory, lanes: [String], criando: Bool, norteAtivo: Bool = false, onSave: @escaping (UserStory?) -> Void, onRemove: @escaping () -> Void) {
        self.story = story
        self.lanes = lanes
        self.criando = criando
        self.norteAtivo = norteAtivo
        self.onSave = onSave
        self.onRemove = onRemove
        _title = State(initialValue: story.title)
        _description = State(initialValue: story.description)
        _acText = State(initialValue: story.acceptanceCriteria.joined(separator: "\n"))
        _priority = State(initialValue: story.priority)
        _estimate = State(initialValue: story.estimate)
        _esforco = State(initialValue: story.esforco)
        _lane = State(initialValue: story.lane)
        _objetivo = State(initialValue: story.objetivo)
        _norte = State(initialValue: story.norteServido)
        _prova = State(initialValue: story.prova)
        _foraText = State(initialValue: story.foraDeEscopo.joined(separator: "\n"))
        _arquivosText = State(initialValue: story.arquivos.joined(separator: "\n"))
        _dependeText = State(initialValue: story.dependencias.joined(separator: "\n"))
    }

    private static func linhas(_ t: String) -> [String] {
        t.components(separatedBy: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    private var faltando: [CardBrainstorm.Falta] {
        CardBrainstorm.faltando(objetivo: objetivo, aceite: Self.linhas(acText), foraDeEscopo: Self.linhas(foraText),
                                norteServido: norte, norteAtivo: norteAtivo)
    }

    /// Rótulo do campo; obrigatório vazio fica em vermelho.
    private func rotulo(_ texto: String, obrigatorio: CardBrainstorm.Falta? = nil) -> some View {
        let falta = obrigatorio.map { faltando.contains($0) } ?? false
        return Text(obrigatorio == nil ? texto : texto + " *")
            .fontePainel(11, falta ? .semibold : .regular)
            .foregroundStyle(falta ? PV.vermelho : PV.mudo)
    }

    private func editor(_ texto: Binding<String>, altura: CGFloat) -> some View {
        TextEditor(text: texto)
            .background(AvisaODesfazer(texto: texto))
            .fontePainel(12)
            .frame(minHeight: altura)
            .padding(6)
            .background(RoundedRectangle(cornerRadius: 6).fill(PV.campo))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(criando ? "Nova história" : "Editar história")
                .fontePainel(16, .semibold)

            TextField("Título", text: $title)
                .textFieldStyle(.roundedBorder)

            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    VStack(alignment: .leading) {
                        rotulo("Objetivo (1 a 3 frases: o resultado)", obrigatorio: .objetivo)
                        editor($objetivo, altura: 40)
                    }
                    VStack(alignment: .leading) {
                        rotulo("Norte servido (trecho do norte que o card move)", obrigatorio: norteAtivo ? .norteServido : nil)
                        editor($norte, altura: 40)
                    }
                    VStack(alignment: .leading) {
                        rotulo("História (Como … quero … para …)")
                        editor($description, altura: 50)
                    }
                    VStack(alignment: .leading) {
                        rotulo("Aceite observável (um por linha)", obrigatorio: .aceite)
                        editor($acText, altura: 50)
                    }
                    VStack(alignment: .leading) {
                        rotulo("Prova (suíte do mapa ou como verificar)")
                        TextField("", text: $prova).textFieldStyle(.roundedBorder)
                    }
                    VStack(alignment: .leading) {
                        rotulo("Fora de escopo (um por linha)", obrigatorio: .foraDeEscopo)
                        editor($foraText, altura: 40)
                    }
                    VStack(alignment: .leading) {
                        rotulo("Arquivos / módulos prováveis (um por linha)")
                        editor($arquivosText, altura: 36)
                    }
                    VStack(alignment: .leading) {
                        rotulo("Depende de (um por linha)")
                        editor($dependeText, altura: 28)
                    }
                }
            }
            .frame(maxHeight: 420)

            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading) {
                    Text("Prioridade").fontePainel(11).foregroundStyle(PV.mudo)
                    Stepper(value: $priority, in: 1...4) { Text("P\(priority)") }
                }
                VStack(alignment: .leading) {
                    Text("Estimativa").fontePainel(11).foregroundStyle(PV.mudo)
                    Stepper(value: $estimate, in: 1...20) { Text("\(estimate) pts") }
                }
                VStack(alignment: .leading) {
                    Text("Esforço").fontePainel(11).foregroundStyle(PV.mudo)
                    Picker("", selection: $esforco) {
                        ForEach(EsforcoHistoria.allCases) { e in
                            Text(e.rotuloTag).tag(e)
                        }
                    }
                    .labelsHidden()
                }
                VStack(alignment: .leading) {
                    Text("Lane").fontePainel(11).foregroundStyle(PV.mudo)
                    Picker("", selection: $lane) {
                        ForEach(lanes, id: \.self) { Text($0).tag($0) }
                    }
                    .labelsHidden()
                }
                Spacer()
            }

            Text(faltando.isEmpty
                 ? "As etiquetas esforço e lane são as mesmas do Linear (grupo esforco + grupo lane)."
                 : String(localized: "* obrigatório para aprovar: \(faltando.map(\.rotuloNaTela).joined(separator: ", "))."))
                .fontePainel(10)
                .foregroundStyle(PV.apagado)

            HStack {
                if !criando {
                    Button("Remover") { onRemove() }
                        .foregroundStyle(PV.vermelho)
                }
                Button("Cancelar") { onSave(nil) }
                Spacer()
                Button("Salvar") {
                    let acs = acText.components(separatedBy: "\n")
                        .map { $0.trimmingCharacters(in: .whitespaces) }
                        .filter { !$0.isEmpty }
                    var updated = story
                    updated.title = title
                    updated.description = description
                    updated.acceptanceCriteria = acs
                    updated.objetivo = objetivo.trimmingCharacters(in: .whitespacesAndNewlines)
                    updated.norteServido = norte.trimmingCharacters(in: .whitespacesAndNewlines)
                    updated.prova = prova.trimmingCharacters(in: .whitespacesAndNewlines)
                    updated.foraDeEscopo = Self.linhas(foraText)
                    updated.arquivos = Self.linhas(arquivosText)
                    updated.dependencias = Self.linhas(dependeText)
                    updated.priority = priority
                    updated.estimate = estimate
                    updated.esforco = esforco
                    updated.lane = lane
                    onSave(updated)
                }
                .buttonStyle(.borderedProminent)
                .tint(PV.azul)
                .disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(minWidth: 560)
    }
}
