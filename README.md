# Somfy Connected Thermostat — Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/)

Intégration Home Assistant pour piloter les **Thermostats Connectés Somfy**
(thermostat Wi-Fi autonome utilisant l'application « Thermostat Connecté
Somfy »), avec deux modes de connexion au choix :

- **Cloud Somfy** : utilise le compte Somfy de l'application mobile. C'est le
  mode adapté à un thermostat Wi-Fi autonome, sans box TaHoma.
- **Local (TaHoma / Connexoon)** : communique directement avec une passerelle
  Overkiz en mode développeur, si le thermostat y est associé.

> ⚠️ Projet non officiel, sans lien avec Somfy. L'API cloud utilisée est celle
> de l'application mobile : elle n'est pas documentée et peut changer sans
> préavis.

## Fonctionnalités

- Entité `climate` : température actuelle, consigne, mode chauffage/arrêt,
  presets (`home`, `away`, `sleep`, `freeze`, `geofencing`).
- Capteurs : humidité et niveau de batterie.
- Rafraîchissement configurable (options de l'intégration).
- Réauthentification automatique lorsque les identifiants ou le jeton ne sont
  plus valides.
- Diagnostics Home Assistant (identifiants masqués).

## Installation via HACS

1. Dans HACS, ouvrez le menu **⋮** → **Dépôts personnalisés**.
2. Ajoutez l'URL de ce dépôt GitHub, catégorie **Intégration**.
3. Installez **Somfy Connected Thermostat**.
4. Redémarrez Home Assistant.
5. **Paramètres → Appareils et services → Ajouter une intégration**, puis
   cherchez **Somfy Connected Thermostat**.

### Installation manuelle

Copiez le dossier `custom_components/somfy_thermostat` dans le dossier
`custom_components/` de votre configuration Home Assistant, puis redémarrez.

## Configuration

### Mode cloud (recommandé pour un thermostat autonome)

1. Choisissez **Compte cloud Somfy**.
2. Saisissez l'adresse e-mail et le mot de passe du compte utilisé dans
   l'application Somfy.
3. L'intégration découvre automatiquement le ou les thermostats du compte.

Remarques :

- La connexion utilise le flux OAuth « password » de l'application mobile.
  La validation en deux étapes (2FA), si elle est activée sur le compte, peut
  empêcher la connexion.
- Les identifiants sont stockés dans l'entrée de configuration Home Assistant
  (dans `.storage`). Ils ne sont envoyés qu'aux serveurs Somfy.
- Les commandes sont envoyées avec la méthode `PATCH` utilisée par l'application
  officielle sur `/target_temperature`. Les températures des presets sont lues
  depuis `/heating_modes` lorsque cet endpoint est disponible.
- Home Assistant s'enregistre comme un « smartphone » du compte (nom
  `Home Assistant`) et s'associe à chaque thermostat, comme le fait
  l'application mobile, afin d'être autorisé à lire les données.
- Un intervalle de 60 secondes ou plus est recommandé pour ménager l'API.

### Mode local (TaHoma / Connexoon uniquement)

1. Activez le **mode développeur** de la passerelle et générez un jeton.
2. Choisissez **Passerelle locale**.
3. Renseignez l'adresse (IP ou nom d'hôte), le jeton, et éventuellement
   désactivez la vérification SSL si la passerelle utilise son certificat
   auto-signé.
4. Le thermostat doit être visible dans la passerelle.

Le mode local ne s'applique pas à un thermostat Wi-Fi autonome non associé à
une box TaHoma/Connexoon : dans ce cas, utilisez le mode cloud.

## Entités créées

| Entité | Description |
| --- | --- |
| `climate.<thermostat>` | Consigne, température, mode chauffage/arrêt, presets |
| `sensor.<thermostat>_humidity` | Humidité ambiante |
| `sensor.<thermostat>_battery` | Niveau de batterie du thermostat |

## Options

**Paramètres → Appareils et services → Somfy Connected Thermostat →
Configurer** permet de modifier l'intervalle d'interrogation
(30 à 600 secondes).

## Limitations connues

- L'API cloud mobile n'est pas officielle : une mise à jour côté Somfy peut
  casser l'intégration.
- Le mode local dépend de ce que la passerelle expose ; certaines
  fonctionnalités (programmation, géofencing) peuvent être indisponibles.
- Les identifiants de l'application mobile (client ID/secret) sont ceux de
  l'application officielle. Ils sont publics dans le binaire de l'application
  et ne contiennent aucune donnée personnelle.
- Le refroidissement et certains modes spécifiques du thermostat ne sont pas
  exposés.

## Dépannage

- **« Somfy a refusé les identifiants »** : vérifiez l'e-mail/mot de passe dans
  l'application Somfy, et l'absence de 2FA.
- **« Aucun thermostat trouvé »** : le compte doit contenir un thermostat
  compatible. Vérifiez qu'il est bien visible dans l'application Somfy.
- **Mode local impossible** : le thermostat autonome n'a pas d'API locale.
- **Accès refusé (HTTP 403) en mode cloud** : lancez
  `python tools/probe_cloud.py` avec le compte concerné. Le script enregistre
  Home Assistant comme smartphone, affiche les réponses des endpoints utiles et
  masque les jetons ; son résultat permet de diagnostiquer le problème.
- Journaux utiles : **Paramètres → Système → Journaux**, filtre
  `somfy_thermostat`.

## Développement

Structure :

```text
custom_components/somfy_thermostat/
├── __init__.py
├── api.py            # clients cloud (th1.somfy.com) et local (Overkiz)
├── climate.py
├── config_flow.py
├── const.py
├── coordinator.py
├── diagnostics.py
├── entity.py
├── manifest.json
├── sensor.py
├── strings.json
└── translations/
    └── fr.json

tools/
└── probe_cloud.py    # diagnostic ponctuel de l'API cloud (sans dépendance)
```

Avant de publier votre fork, pensez à mettre à jour `codeowners`,
`documentation` et `issue_tracker` dans `manifest.json`.

## Licence

MIT — voir [LICENSE](LICENSE).
