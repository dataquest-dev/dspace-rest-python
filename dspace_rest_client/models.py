# This software is licenced under the BSD 3-Clause licence
# available at https://opensource.org/licenses/BSD-3-Clause
# and described in the LICENSE.txt file in the root of this project

"""
DSpace REST API client library models.
Intended to make interacting with DSpace in Python 3 easier, particularly
when creating, updating, retrieving and deleting DSpace Objects.

@author Kim Shepherd <kim@shepherd.nz>
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

_logger = logging.getLogger("dspace.models")
# library: records are dropped unless the application configures logging
if not any(isinstance(h, logging.NullHandler) for h in _logger.handlers):
    _logger.addHandler(logging.NullHandler())

__all__ = ['DSpaceObject', 'HALResource', 'ExternalDataObject', 'SimpleDSpaceObject', 'Community',
           'Collection', 'Item', 'Bundle', 'Bitstream', 'User', 'Group', 'ResourcePolicy']


class HALResource:
    """
    Base class to represent HAL+JSON API resources
    """
    links = {}
    type = None

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor
        @param api_resource: optional API resource (JSON) from a GET response or successful POST can populate instance
        """
        self._from_d = None
        if api_resource is not None:
            self._from_d = api_resource
            if 'type' in api_resource:
                self.type = api_resource['type']
            if '_links' in api_resource:
                self.links = api_resource['_links'].copy()
            else:
                self.links = {'self': {'href': None}}
            if '_embedded' in api_resource:
                self.embedded = api_resource['_embedded'].copy()
            else:
                self.embedded = {}

class AddressableHALResource(HALResource):
    id = None
    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(api_resource)
        if api_resource is not None:
            if 'id' in api_resource:
                self.id = api_resource['id']

    def as_dict(self) -> Dict[str, Any]:
        return {'id': self.id}

class ExternalDataObject(HALResource):
    """
    Generic External Data Object as configured in DSpace's external data providers framework
    """
    id = None
    display = None
    value = None
    externalSource = None
    metadata = {}

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor
        @param api_resource: optional API resource (JSON) from a GET response or successful POST can populate instance
        """
        super().__init__(api_resource)

        self.metadata = {}

        if api_resource is not None:
            if 'id' in api_resource:
                self.id = api_resource['id']
            if 'display' in api_resource:
                self.display = api_resource['display']
            if 'value' in api_resource:
                self.value = api_resource['value']
            if 'externalSource' in api_resource:
                self.externalSource = api_resource['externalSource']
            if 'metadata' in api_resource:
                self.metadata = api_resource['metadata'].copy()

    def get_metadata_values(self, field: str) -> list:
        """
        Return metadata values as simple list of strings
        @param field: DSpace field, eg. dc.creator
        @return: list of strings
        """
        values = []
        if field in self.metadata:
            values = self.metadata[field]
        return values


class DSpaceObject(HALResource):
    """
    Base class to represent DSpaceObject API resources
    The variables here are present in an _embedded response and the ones required for POST / PUT / PATCH
    operations are included in the dict returned by asDict(). Implements toJSON() as well.
    This class can be used on its own but is generally expected to be extended by other types: Item, Bitstream, etc.
    """
    uuid = None
    name = None
    handle = None
    metadata = {}
    lastModified = None
    type = None
    parent = None

    def __init__(
        self,
        api_resource: Optional[Dict[str, Any]] = None,
        dso: Optional[DSpaceObject] = None,
    ) -> None:
        """
        Default constructor
        @param api_resource: optional API resource (JSON) from a GET response or successful POST can populate instance
        """
        super().__init__(api_resource)
        self.type = None
        self.metadata = {}

        if dso is not None:
            api_resource = dso.as_dict()
            self.links = dso.links.copy()
        if api_resource is not None:
            if 'id' in api_resource:
                self.id = api_resource['id']
            if 'uuid' in api_resource:
                self.uuid = api_resource['uuid']
            if 'type' in api_resource:
                self.type = api_resource['type']
            if 'name' in api_resource:
                self.name = api_resource['name']
            if 'handle' in api_resource:
                self.handle = api_resource['handle']
            if 'metadata' in api_resource:
                self.metadata = api_resource['metadata'].copy()
            # Python interprets _ prefix as private so for now, renaming this and handling it separately
            # alternatively - each item could implement getters, or a public method to return links
            if '_links' in api_resource:
                self.links = api_resource['_links'].copy()

    @property
    def resourcePolicies(self) -> Any:
        return (self._from_d or {}).get('resourcePolicies')

    def add_metadata(
        self,
        field: str,
        value,
        language=None,
        authority=None,
        confidence: int = -1,
        place=None,
    ) -> Optional[DSpaceObject]:
        """
        Add metadata to a DSO. This is performed on the local object only, it is not an API operation (see patch)
        This is useful when constructing new objects for ingest.
        When doing simple changes like "retrieve a DSO, add some metadata, update" then it is best to use a patch
        operation, not this clas method. See
        :param field:
        :param value:
        :param language:
        :param authority:
        :param confidence:
        :param place:
        :return:
        """
        if field is None or value is None:
            return None
        if field in self.metadata:
            values = self.metadata[field]
            # Ensure we don't accidentally duplicate place value. If this place already exists, the user
            # should use a patch operation or we should allow another way to re-order / re-calc place?
            # For now, we'll just set place to none if it matches an existing place
            for v in values:
                if v['place'] == place:
                    place = None
                    break
        else:
            values = []
        values.append({"value": value, "language": language,
                       "authority": authority, "confidence": confidence, "place": place})
        self.metadata[field] = values

        # Return this as an easy way for caller to inspect or use
        return self

    def clear_metadata(self, field: Optional[str] = None, value=None) -> None:
        if field is None:
            self.metadata = {}
        elif field in self.metadata:
            if value is None:
                self.metadata.pop(field)
            else:
                updated = []
                for v in self.metadata[field]:
                    if v != value:
                        updated.append(v)
                self.metadata[field] = updated

    def as_dict(self) -> Dict[str, Any]:
        """
        Return custom dict of this DSpaceObject with specific attributes included (no _links, etc.)
        @return: dict of this DSpaceObject for API use
        """
        return {
            'uuid': self.uuid,
            'name': self.name,
            'handle': self.handle,
            'metadata': self.metadata,
            'lastModified': self.lastModified,
            'type': self.type,
        }

    def to_json(self) -> str:
        return json.dumps(self, default=lambda o: o.__dict__, sort_keys=True, indent=None)

    def to_json_pretty(self) -> str:
        return json.dumps(self, default=lambda o: o.__dict__, sort_keys=True, indent=4)


class SimpleDSpaceObject(DSpaceObject):
    """
    Objects that share similar simple API methods eg. PUT update for full metadata replacement, can have handles, etc.
    By default this is Item, Community, Collection classes
    """


class Item(SimpleDSpaceObject):
    """
    Extends DSpaceObject to implement specific attributes and functions for items
    """
    type = 'item'
    inArchive = False
    discoverable = False
    withdrawn = False
    metadata = {}

    def __init__(
        self,
        api_resource: Optional[Dict[str, Any]] = None,
        dso: Optional[DSpaceObject] = None,
    ) -> None:
        """
        Default constructor. Call DSpaceObject init then set item-specific attributes
        @param api_resource: API result object to use as initial data
        """
        if dso is not None:
            api_resource = dso.as_dict()
            super().__init__(dso=dso)
        else:
            super().__init__(api_resource)

        if api_resource is not None:
            self.type = 'item'
            self.inArchive = api_resource['inArchive'] if 'inArchive' in api_resource else True
            self.discoverable = api_resource['discoverable'] if 'discoverable' in api_resource else False
            self.withdrawn = api_resource['withdrawn'] if 'withdrawn' in api_resource else False

    def get_metadata_values(self, field: str) -> list:
        """
        Return metadata values as simple list of strings
        @param field: DSpace field, eg. dc.creator
        @return: list of strings
        """
        values = []
        if field in self.metadata:
            values = self.metadata[field]
        return values

    def as_dict(self) -> Dict[str, Any]:
        """
        Return a dict representation of this Item, based on super with item-specific attributes added
        @return: dict of Item for API use
        """
        dso_dict = super().as_dict()
        item_dict = {'inArchive': self.inArchive, 'discoverable': self.discoverable, 'withdrawn': self.withdrawn}
        return {**dso_dict, **item_dict}

    @classmethod
    def from_dso(cls, dso: DSpaceObject) -> Item:
        # Create new Item and copy everything over from this dso
        item = cls()
        for key, value in dso.__dict__.items():
            item.__dict__[key] = value
        return item


class Community(SimpleDSpaceObject):
    """
    Extends DSpaceObject to implement specific attributes and functions for communities
    """
    type = 'community'

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor. Call DSpaceObject init then set item-specific attributes
        @param api_resource: API result object to use as initial data
        """
        super().__init__(api_resource)
        self.type = 'community'

    def as_dict(self) -> Dict[str, Any]:
        """
        Return a dict representation of this Community, based on super with community-specific attributes added
        @return: dict of Item for API use
        """
        dso_dict = super().as_dict()
        # TODO: More community-specific stuff
        community_dict = {}
        return {**dso_dict, **community_dict}


class Collection(SimpleDSpaceObject):
    """
    Extends DSpaceObject to implement specific attributes and functions for collections
    """
    type = 'collection'

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor. Call DSpaceObject init then set collection-specific attributes
        @param api_resource: API result object to use as initial data
        """
        super().__init__(api_resource)
        self.type = 'collection'

    def as_dict(self) -> Dict[str, Any]:
        """
        Return a dict representation of this Collection, based on super with collection-specific attributes added
        @return: dict of Item for API use
        """
        dso_dict = super().as_dict()
        collection_dict = {}
        return {**dso_dict, **collection_dict}


class Bundle(DSpaceObject):
    """
    Extends DSpaceObject to implement specific attributes and functions for bundles
    """
    type = 'bundle'

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor. Call DSpaceObject init then set bundle-specific attributes
        @param api_resource: API result object to use as initial data
        """
        super().__init__(api_resource)
        self.type = 'bundle'

    def as_dict(self) -> Dict[str, Any]:
        """
        Return a dict representation of this Bundle, based on super with bundle-specific attributes added
        @return: dict of Bundle for API use
        """
        dso_dict = super().as_dict()
        bundle_dict = {}
        return {**dso_dict, **bundle_dict}


class Bitstream(DSpaceObject):
    """
    Extends DSpaceObject to implement specific attributes and functions for bundles
    """
    type = 'bitstream'
    # Bitstream has a few extra fields specific to file storage
    bundleName = None
    sizeBytes = None
    checkSum = {
        'checkSumAlgorithm': 'MD5',
        'value': None
    }
    sequenceId = None

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor. Call DSpaceObject init then set bitstream-specific attributes
        @param api_resource: API result object to use as initial data
        """
        super().__init__(api_resource)
        self.type = 'bitstream'
        # tolerate Bitstream(None): other models guard this, and without it the
        # membership tests below raise TypeError on a None api_resource.
        api_resource = api_resource or {}
        if 'bundleName' in api_resource:
            self.bundleName = api_resource['bundleName']
        if 'sizeBytes' in api_resource:
            self.sizeBytes = api_resource['sizeBytes']
        if 'checkSum' in api_resource:
            self.checkSum = api_resource['checkSum']
        if 'sequenceId' in api_resource:
            self.sequenceId = api_resource['sequenceId']

    def as_dict(self) -> Dict[str, Any]:
        """
        Return a dict representation of this Bitstream, based on super with bitstream-specific attributes added
        @return: dict of Bitstream for API use
        """
        dso_dict = super().as_dict()
        bitstream_dict = {'bundleName': self.bundleName, 'sizeBytes': self.sizeBytes, 'checkSum': self.checkSum,
                          'sequenceId': self.sequenceId}
        return {**dso_dict, **bitstream_dict}


class Group(DSpaceObject):
    """
    Extends DSpaceObject to implement specific attributes and methods for groups (aka. EPersonGroups)
    """
    type = 'group'
    name = None
    permanent = False

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor. Call DSpaceObject init then set group-specific attributes
        @param api_resource: API result object to use as initial data
        """
        api_resource = api_resource or {}
        super().__init__(api_resource)
        self.type = 'group'
        if 'name' in api_resource:
            self.name = api_resource['name']
        if 'permanent' in api_resource:
            self.permanent = api_resource['permanent']

    def as_dict(self) -> Dict[str, Any]:
        """
        Return a dict representation of this Group, based on super with group-specific attributes added
        @return: dict of Group for API use
        """
        dso_dict = super().as_dict()
        group_dict = {'name': self.name, 'permanent': self.permanent}
        return {**dso_dict, **group_dict}


class User(SimpleDSpaceObject):
    """
    Extends DSpaceObject to implement specific attributes and methods for users (aka. EPersons)
    """
    type = 'user'
    name = None
    netid = None
    lastActive = None
    canLogIn = False
    email = None
    requireCertificate = False
    selfRegistered = False

    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor. Call DSpaceObject init then set user-specific attributes
        @param api_resource: API result object to use as initial data
        """
        api_resource = api_resource or {}
        super().__init__(api_resource)
        self.type = 'user'
        if 'name' in api_resource:
            self.name = api_resource['name']
        if 'netid' in api_resource:
            self.netid = api_resource['netid']
        if 'lastActive' in api_resource:
            self.lastActive = api_resource['lastActive']
        if 'canLogIn' in api_resource:
            self.canLogIn = api_resource['canLogIn']
        if 'email' in api_resource:
            self.email = api_resource['email']
        if 'requireCertificate' in api_resource:
            self.requireCertificate = api_resource['requireCertificate']
        if 'selfRegistered' in api_resource:
            self.selfRegistered = api_resource['selfRegistered']

    def as_dict(self) -> Dict[str, Any]:
        """
        Return a dict representation of this User, based on super with user-specific attributes added
        @return: dict of User for API use
        """
        dso_dict = super().as_dict()
        user_dict = {'name': self.name, 'netid': self.netid, 'lastActive': self.lastActive, 'canLogIn': self.canLogIn,
                     'email': self.email, 'requireCertificate': self.requireCertificate,
                     'selfRegistered': self.selfRegistered}
        return {**dso_dict, **user_dict}

class InProgressSubmission(AddressableHALResource):
    lastModified = None
    step = None
    sections = {}
    type = None

    def __init__(self, api_resource: Dict[str, Any]) -> None:
        super().__init__(api_resource)
        if 'lastModified' in api_resource:
            self.lastModified = api_resource['lastModified']
        if 'step' in api_resource:
            self.step = api_resource['step']
        if 'sections' in api_resource:
            self.sections = api_resource['sections'].copy()
        if 'type' in api_resource:
            self.type = api_resource['type']

    def as_dict(self) -> Dict[str, Any]:
        parent_dict = super().as_dict()
        submission_dict = {
            'lastModified': self.lastModified,
            'step': self.step,
            'sections': self.sections,
            'type': self.type
        }
        return {**parent_dict, **submission_dict}

class WorkspaceItem(InProgressSubmission):
    pass

class EntityType(AddressableHALResource):
    """
    Extends Addressable HAL Resource to model an entity type (aka item type)
    used in entities and relationships. For example, Publication, Person, Project and Journal
    are all common entity types used in DSpace 7+
    """
    def __init__(self, api_resource: Dict[str, Any]) -> None:
        super().__init__(api_resource)
        if 'label' in api_resource:
            self.label = api_resource['label']
        if 'type' in api_resource:
            self.type = api_resource['type']

class RelationshipType(AddressableHALResource):
    """
    TODO: RelationshipType
    """
    def __init__(self, api_resource: Dict[str, Any]) -> None:
        super().__init__(api_resource)

class License(AddressableHALResource):
    """
    Specific attributes and functions for licenses
    """
    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(api_resource)
        api_resource = api_resource or {}
        self.type = 'clarinlicense'
        self.name = api_resource.get('name')
        self.definition = api_resource.get('definition')
        self.confirmation = api_resource.get('confirmation', 0)
        self.requiredInfo = api_resource.get('requiredInfo')
        license_label_value = api_resource.get('clarinLicenseLabel')
        self.licenseLabel = Label(license_label_value) if license_label_value else None
        self.extendedLicenseLabel = [Label(label) for label in
                                     api_resource.get('extendedClarinLicenseLabels', [])]
        self.bitstream = api_resource.get('bitstreams')

    def to_dict(self) -> Dict[str, Any]:
        return {
            'name': self.name,
            'license_id': self.id,
            'definition': self.definition,
            'confirmation': self.confirmation,
            'required_info': self.requiredInfo,
            'label_id': self.licenseLabel.id if self.licenseLabel else None,
        }


class Label(AddressableHALResource):
    """
    Specific attributes and functions for licenses
    """
    def __init__(self, api_resource: Optional[Dict[str, Any]] = None) -> None:
        """
        Default constructor. Call DSpaceObject init then set label-specific attributes
        @param api_resource: API result object to use as initial data
        """
        super().__init__(api_resource)
        api_resource = api_resource or {}
        self.type = 'clarinlicenselabel'
        self.label = api_resource.get('label')
        self.title = api_resource.get('title')
        self.icon = api_resource.get('icon')
        self.extended = api_resource.get('extended', False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'label_id': self.id,
            'label': self.label,
            'title': self.title,
            'icon': self.icon,
            'is_extended': self.extended
        }


class ResourcePolicy(AddressableHALResource):
    """
        DQ specific. Extends Addressable HAL Resource to model a resource policy.
    """
    def __init__(self, api_resource: Dict[str, Any]) -> None:
        super().__init__(api_resource)
        api_resource = api_resource or {}
        self.name = api_resource.get('name')
        self.description = api_resource.get('description')
        self.startDate = api_resource.get('startDate')
        self.endDate = api_resource.get('endDate')
        self.type = api_resource.get('type')
        self.action = api_resource.get('action')
        self.policyType = api_resource.get('policyType')
        # Check for direct groupName/groupUUID (cached format from as_dict())
        self.groupName = api_resource.get('groupName')
        self.groupUUID = api_resource.get('groupUUID')
        # If not found, try extracting from _embedded structure (live API format).
        # A policy is granted to a group OR to an eperson; the other one is null.
        if self.groupName is None and '_embedded' in api_resource:
            embedded = api_resource['_embedded'] or {}
            group = embedded.get('group')
            if group:
                self.groupName = group.get('name')
                self.groupUUID = group.get('uuid')
            elif not embedded.get('eperson'):
                _logger.warning(
                    f'Resource policy [{self.id}] has neither a group nor an eperson')

    def as_dict(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'name': self.name,
            'type': self.type,
            'description': self.description,
            'startDate': self.startDate,
            'endDate': self.endDate,
            'action': self.action,
            'policyType': self.policyType,
            'groupName': self.groupName,
            'groupUUID': self.groupUUID,
        }

    def __repr__(self) -> str:
        return f"ResourcePolicy: {self.name} [{self.groupName}] [action: {self.action}] [type: {self.type}]"
