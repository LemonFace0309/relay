import Foundation
import Security

/// The device token, kept as a generic password in the login Keychain, one per host address.
enum Keychain {
    private static let service = "com.charles.relayformac.token"

    static func token(for host: URL) -> String? {
        var query = item(for: host)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func save(_ token: String, for host: URL) throws {
        let data = Data(token.utf8)
        let updated = SecItemUpdate(item(for: host) as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        guard updated == errSecItemNotFound else {
            if updated != errSecSuccess { throw KeychainError(status: updated) }
            return
        }
        var attributes = item(for: host)
        attributes[kSecValueData as String] = data
        attributes[kSecAttrLabel as String] = "Relay for Mac: \(host.host() ?? host.absoluteString)"
        let added = SecItemAdd(attributes as CFDictionary, nil)
        if added != errSecSuccess { throw KeychainError(status: added) }
    }

    static func delete(for host: URL) {
        SecItemDelete(item(for: host) as CFDictionary)
    }

    private static func item(for host: URL) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: host.absoluteString]
    }
}

struct KeychainError: LocalizedError {
    let status: OSStatus

    var errorDescription: String? {
        let reason = SecCopyErrorMessageString(status, nil) as String? ?? "error \(status)"
        return "Couldn't save the token in the Keychain: \(reason)"
    }
}
