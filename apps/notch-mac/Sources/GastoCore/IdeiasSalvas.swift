import Darwin
import Foundation

/// As ideias do Brainstorm neste Mac: `ideias/<uuid>/ideia.json`.
///
/// É o único escritor da pasta. Usar só na thread principal. Um só processo usa as ideias: quem
/// não tem a trava fica com `bloqueio` e não lê, não muda nem grava.
///
/// Pasta, relógio, agendador, Lixeira e gravação não têm valor padrão: teste nenhum toca em dado
/// real por esquecimento.
public final class IdeiasSalvas {
    static let intervalo: TimeInterval = 0.5
    static let nomeArquivo = "ideia.json"

    private let pasta: URL
    private let relogio: () -> Date
    private let agendar: (TimeInterval, @escaping () -> Void) -> Void
    private let lixeira: (URL) throws -> Void
    private let gravar: (Data, URL, Bool) throws -> Void

    private var ideias: [UUID: IdeiaBrainstorm] = [:]
    /// Têm arquivo no disco.
    private var gravadas: Set<UUID> = []
    /// Mudaram desde a última gravação.
    private var sujas: Set<UUID> = []
    private var agendado = false
    private var trava: Int32 = -1

    /// Ideias do disco que não abriram. Os arquivos delas ficam como estão.
    public private(set) var problemas: [UUID: ProblemaIdeia] = [:]
    /// Ideias não salvas, com o motivo.
    public private(set) var falhas: [UUID: String] = [:]
    /// Por que este processo não usa as ideias. `nil` = tem a trava.
    public private(set) var bloqueio: String?
    /// A ideia que está mandando cards. Uma por vez no app.
    public private(set) var enviando: UUID?
    /// Chamado antes de qualquer mudança que a tela mostra.
    public var aoMudar: () -> Void = {}

    /// `gravar`: dados, arquivo e se é a primeira gravação daquela ideia.
    public init(pasta: URL, relogio: @escaping () -> Date,
                agendar: @escaping (TimeInterval, @escaping () -> Void) -> Void,
                lixeira: @escaping (URL) throws -> Void,
                gravar: @escaping (Data, URL, Bool) throws -> Void) {
        self.pasta = pasta
        self.relogio = relogio
        self.agendar = agendar
        self.lixeira = lixeira
        self.gravar = gravar
        tentarTrava()
    }

    deinit { if trava >= 0 { close(trava) } }

    // MARK: Trava e leitura

    /// Tenta ficar com as ideias. Ao conseguir, lê o disco. Com a trava na mão, não faz nada.
    @discardableResult
    public func tentarTrava() -> Bool {
        guard trava < 0 else { return true }
        aoMudar()
        do {
            try FileManager.default.createDirectory(at: pasta, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            guard chmod(pasta.path, 0o700) == 0 else { throw ErroDeDisco(errno) }
            // CLOEXEC: um CLI iniciado pelo app não pode herdar a trava e segurá-la depois dele.
            let fd = open(pasta.appendingPathComponent(".trava").path, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0o600)
            guard fd >= 0 else { throw ErroDeDisco(errno) }
            guard flock(fd, LOCK_EX | LOCK_NB) == 0 else {
                let erro = errno
                close(fd)
                if erro == EWOULDBLOCK {
                    bloqueio = String(localized: "Outra cópia do TuttiDash está com as ideias abertas")
                    return false
                }
                throw ErroDeDisco(erro)
            }
            do { try lerTudo() } catch {
                close(fd)
                throw error
            }
            trava = fd
            bloqueio = nil
            return true
        } catch {
            bloqueio = String(localized: "Não foi possível abrir a pasta das ideias: \(error.localizedDescription)")
            return false
        }
    }

    private func lerTudo() throws {
        var lidas: [UUID: IdeiaBrainstorm] = [:]
        var ruins: [UUID: ProblemaIdeia] = [:]
        for nome in try FileManager.default.contentsOfDirectory(atPath: pasta.path) {
            guard let id = UUID(uuidString: nome) else { continue }
            do {
                guard let dados = try Self.lerArquivo(arquivo(id)) else { continue }
                lidas[id] = try ArquivoIdeia.ler(dados, pasta: id)
            } catch {
                ruins[id] = error as? ProblemaIdeia ?? .ilegivel
            }
        }
        ideias = lidas
        gravadas = Set(lidas.keys)
        problemas = ruins
    }

    /// `nil` = a pasta não chegou a ter arquivo (o app fechou antes da primeira gravação).
    private static func lerArquivo(_ url: URL) throws -> Data? {
        let fd = open(url.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
        if fd < 0 {
            if errno == ENOENT || errno == ENOTDIR { return nil }
            throw ErroDeDisco(errno)
        }
        return try FileHandle(fileDescriptor: fd, closeOnDealloc: true).readToEnd() ?? Data()
    }

    private func pastaDa(_ id: UUID) -> URL { pasta.appendingPathComponent(id.uuidString, isDirectory: true) }
    private func arquivo(_ id: UUID) -> URL { pastaDa(id).appendingPathComponent(Self.nomeArquivo) }

    /// Pastas das ideias que não abriram, para mostrar no Finder.
    public var pastasComProblema: [URL] { problemas.keys.map(pastaDa) }

    // MARK: Lista

    public func ideia(_ id: UUID) -> IdeiaBrainstorm? { ideias[id] }

    /// Em branco e nunca salva: não aparece na lista e não há o que apagar.
    public func soNaMemoria(_ id: UUID) -> Bool { ideias[id].map(emBrancoSemArquivo) ?? true }

    /// Da mais recente para a mais antiga. Ideia em branco que nunca foi salva não aparece.
    public func lista(onde: (ContextoSalvo) -> Bool) -> [UUID] {
        ideias.values.filter { onde($0.contexto) && !emBrancoSemArquivo($0) }
            .sorted { ($0.alteradaEm, $0.id.uuidString) > ($1.alteradaEm, $1.id.uuidString) }
            .map(\.id)
    }

    public func lista(projeto: String) -> [UUID] { lista { $0 == .projeto(projeto) } }

    public var semProjeto: [UUID] { lista { $0 == .semProjeto } }

    /// Ideias de projeto que saiu do cadastro.
    public func foraDoCadastro(_ projetos: [ProjetoCadastro]) -> [UUID] {
        lista { ContextoBrainstorm.resolver($0, repositorio: "", em: projetos) == .foraDoCadastro }
    }

    // MARK: Abrir

    /// A ideia mais recente do projeto; sem nenhuma, uma em branco. Não grava.
    public func abrir(projeto: String) -> UUID? {
        lista(projeto: projeto).first ?? emBranco(.projeto(projeto)) ?? nova(contexto: .projeto(projeto), repositorio: "")
    }

    /// A ideia da primeira tela: a última do projeto escolhido antes, senão do principal.
    /// Sem projeto que valha, a última sem projeto. Repetir devolve a mesma e não grava.
    public func abrirInicial(escolhido: String, repositorio: String, projetos: [ProjetoCadastro]) -> UUID? {
        guard let projeto = ProjetosConfig.contexto(projetos, escolhido: escolhido) else {
            return semProjeto.first ?? nova(contexto: .semProjeto, repositorio: "")
        }
        let id = projeto.projetoID
        return lista(projeto: id).first ?? emBranco(.projeto(id))
            ?? nova(contexto: .projeto(id), repositorio: id == escolhido ? repositorio : "")
    }

    /// Só a ideia em branco e sem projeto passa ao principal, e só na memória.
    @discardableResult
    public func adotarPrincipal(_ id: UUID, projetos: [ProjetoCadastro]) -> Bool {
        guard bloqueio == nil, var i = ideias[id], i.contexto == .semProjeto, emBrancoSemArquivo(i),
              let principal = ProjetosConfig.padrao(projetos) else { return false }
        aoMudar()
        i.contexto = .projeto(principal.projetoID)
        ideias[id] = i
        return true
    }

    // MARK: Mudar

    /// Ideia nova, só na memória até ter conteúdo. Já havendo uma em branco no mesmo contexto,
    /// devolve essa, no repositório pedido. `nil` = sem a trava, ou contexto vazio.
    public func nova(contexto: ContextoSalvo, repositorio: String) -> UUID? {
        guard bloqueio == nil, contexto.valido else { return nil }
        if let vazia = emBranco(contexto) {
            if ideias[vazia]?.repositorio != repositorio {
                aoMudar()
                ideias[vazia]?.repositorio = repositorio
            }
            return vazia
        }
        aoMudar()
        let i = IdeiaBrainstorm(id: UUID(), contexto: contexto, repositorio: repositorio, criadaEm: relogio())
        ideias[i.id] = i
        return i.id
    }

    private func emBranco(_ contexto: ContextoSalvo) -> UUID? {
        ideias.values.first { $0.contexto == contexto && emBrancoSemArquivo($0) }?.id
    }

    private func emBrancoSemArquivo(_ i: IdeiaBrainstorm) -> Bool { i.emBranco && !gravadas.contains(i.id) }

    /// O único jeito de mudar uma ideia. Conteúdo novo é gravado em até 0,5 s; o que é só da tela
    /// não grava. `nil` = a ideia não existe mais, ou este processo não tem a trava.
    @discardableResult
    public func mudar<T>(_ id: UUID, _ m: (inout IdeiaBrainstorm) -> T) -> T? {
        guard bloqueio == nil, let antes = ideias[id] else { return nil }
        aoMudar()
        var depois = antes
        let resultado = m(&depois)
        if depois.conteudo != antes.conteudo {
            depois.alteradaEm = ArquivoIdeia.emMilissegundos(relogio())
            sujas.insert(id)
            agendarGravacao()
        }
        ideias[id] = depois
        return resultado
    }

    // MARK: Envio

    /// `false` = outra ideia está enviando, ou esta está ocupada.
    public func iniciarEnvio(_ id: UUID) -> Bool {
        guard enviando == nil, mudar(id, { $0.quadro.iniciarEnvio() }) == true else { return false }
        enviando = id
        return true
    }

    public func terminarEnvio(_ id: UUID) {
        guard enviando == id else { return }
        enviando = nil
        mudar(id) { $0.quadro.terminarEnvio() }
    }

    // MARK: Apagar

    /// O que se perde de vista ao apagar: cards que podem estar no Linear e os que já estão.
    public func pendencias(_ id: UUID) -> (incertos: [String], enviados: [(identifier: String?, url: String?)]) {
        let enviados = ideias[id]?.enviados ?? []
        return (enviados.filter { $0.fase == .incerto }.map(\.titulo),
                enviados.filter { $0.fase == .enviado }.map { ($0.identifier, $0.url) })
    }

    /// Por que não dá para apagar agora. `nil` = dá.
    public func travaApagar(_ id: UUID) -> String? {
        bloqueio ?? (enviando == id ? TravaBrainstorm.enviandoCards : nil)
    }

    /// Move só a pasta desta ideia para a Lixeira. Se falhar, a ideia continua.
    public func apagar(_ id: UUID) throws {
        if let motivo = travaApagar(id) { throw ErroDeDisco(motivo) }
        guard ideias[id] != nil else { return }
        // A Lixeira guarda a última versão; se não der para gravar, guarda a anterior. Sem
        // nenhuma no disco não há o que guardar: a ideia fica, com o motivo.
        do { try salvarAgora(id) } catch where !gravadas.contains(id) { throw error } catch {}
        if gravadas.contains(id), FileManager.default.fileExists(atPath: pastaDa(id).path) {
            try lixeira(pastaDa(id))
        }
        aoMudar()
        ideias[id] = nil
        gravadas.remove(id)
        sujas.remove(id)
        falhas[id] = nil
    }

    // MARK: Gravar

    /// Um agendamento por vez: mudança contínua não adia a gravação.
    private func agendarGravacao() {
        guard !agendado else { return }
        agendado = true
        agendar(Self.intervalo) { [weak self] in
            self?.agendado = false
            self?.salvarTudo()
        }
    }

    /// Grava já. Ideia em branco que nunca foi salva não vira arquivo.
    public func salvarAgora(_ id: UUID) throws {
        if let bloqueio { throw ErroDeDisco(bloqueio) }
        guard let i = ideias[id], sujas.contains(id), !emBrancoSemArquivo(i) else { return }
        do {
            try gravar(ArquivoIdeia.escrever(i), arquivo(id), !gravadas.contains(id))
        } catch {
            aoMudar()
            falhas[id] = error.localizedDescription
            throw error
        }
        gravadas.insert(id)
        sujas.remove(id)
        if falhas[id] != nil {
            aoMudar()
            falhas[id] = nil
        }
    }

    /// Grava tudo o que mudou. O que falhar fica em `falhas` e na memória.
    public func salvarTudo() {
        guard bloqueio == nil else { return }
        for id in sujas { try? salvarAgora(id) }
    }

    /// Troca atômica: temporário na mesma pasta, `F_FULLFSYNC` e `rename`. A primeira gravação
    /// falha se já houver arquivo. O nome fixo do temporário não deixa sobras acumularem.
    public static func gravarNoDisco(_ dados: Data, _ url: URL, _ primeira: Bool) throws {
        let pasta = url.deletingLastPathComponent().path
        guard mkdir(pasta, 0o700) == 0 || errno == EEXIST, chmod(pasta, 0o700) == 0 else { throw ErroDeDisco(errno) }
        let tmp = url.appendingPathExtension("tmp").path
        // Apagar antes de criar com EXCL: um atalho deixado ali some sem ser seguido.
        guard unlink(tmp) == 0 || errno == ENOENT else { throw ErroDeDisco(errno) }
        let fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw ErroDeDisco(errno) }
        do {
            defer { close(fd) }
            try dados.withUnsafeBytes { bruto in
                var feito = 0
                while feito < bruto.count {
                    let n = write(fd, bruto.baseAddress! + feito, bruto.count - feito)
                    if n < 0 {
                        if errno == EINTR { continue }
                        throw ErroDeDisco(errno)
                    }
                    feito += n
                }
            }
            // Volume que não conhece F_FULLFSYNC ainda aceita fsync.
            guard fcntl(fd, F_FULLFSYNC) == 0 || fsync(fd) == 0 else { throw ErroDeDisco(errno) }
        } catch {
            unlink(tmp)
            throw error
        }
        guard (primeira ? renamex_np(tmp, url.path, UInt32(RENAME_EXCL)) : rename(tmp, url.path)) == 0 else {
            let erro = errno
            unlink(tmp)
            throw ErroDeDisco(erro)
        }
        // O nome novo também precisa sobreviver à falta de energia. Aqui a troca já valeu.
        let dir = open(pasta, O_RDONLY | O_CLOEXEC)
        if dir >= 0 {
            _ = fsync(dir)
            close(dir)
        }
    }
}

/// Falha do sistema de arquivos, com o motivo para a tela.
struct ErroDeDisco: LocalizedError, Equatable {
    let motivo: String
    var errorDescription: String? { motivo }

    init(_ motivo: String) { self.motivo = motivo }

    init(_ codigo: Int32) {
        switch codigo {
        case ENOSPC, EDQUOT: motivo = String(localized: "não há espaço no disco")
        case EACCES, EPERM, EROFS: motivo = String(localized: "sem permissão para gravar na pasta das ideias")
        case EEXIST: motivo = String(localized: "já existe uma ideia com este número")
        default: motivo = String(cString: strerror(codigo))
        }
    }
}
