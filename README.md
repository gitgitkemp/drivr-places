# Drivr plaatsen

Waarschuwingen (vaste flitsers, roodlichtcamera's, trajectcontroles, overwegen, scholen) en minimap-iconen
(tankstations, laadpalen, parkeren, wasstraten, eten) voor de Drivr-app, als tegels op zoom 10.

- Wekelijks gemaakt door GitHub Actions uit OpenStreetMap-extracten van Geofabrik (`make_places.py`).
- `rules.json` bepaalt per land of vaste flitsers erin mogen, alleen als gevarenzone, of niet.
  Landen die er niet in staan krijgen geen flitsers of trajectcontroles.
- Formaat: zie de kop van `make_places.py`.

Data: © OpenStreetMap-bijdragers, ODbL.
