"""Synthetic checks of Commons page identity, licenses and rights notices."""
from dataclasses import replace
import unittest
from urllib.parse import parse_qs, urlsplit

from debrailler_dataset import commons, download as base


def api_body(photo):
    return {'batchcomplete': True, 'query': {'pages': [{
        'pageid': int(photo.id.removeprefix('commons-')), 'ns': 6,
        'title': 'File:' + commons.commons_file(photo.credit['source']), 'canonicalurl': photo.credit['source'],
        'lastrevid': photo.lastrevid,
        'imageinfo': [{'url': photo.url + '?' + commons.TRACKING, 'descriptionurl': photo.credit['source'],
                      'timestamp': '2013-09-16T13:21:46Z', 'sha1': photo.sha1, 'size': photo.bytes, 'mime': photo.mime,
                      'extmetadata': {'LicenseShortName': {'value': photo.credit['license']},
                                       'LicenseUrl': {'value': photo.credit['license_url'].replace('https:', 'http:')},
                                       'Restrictions': {'value': ''}}}]
    }]}}


def image_history(payload):
    payload.pop('batchcomplete')
    payload['continue'] = {'iistart': '2013-09-16T13:19:44Z', 'continue': '||info'}
    return payload


def notices_body(photo):
    return {'parse': {
        'pageid': int(photo.id.removeprefix('commons-')),
        'title': 'File:' + commons.commons_file(photo.credit['source']), 'revid': photo.lastrevid,
        'categories': [{'category': 'Example', 'sortkey': ''}],
        'templates': [{'ns': 10, 'title': 'Template:Information', 'exists': True}], 'parsewarnings': [],
    }}


class TestCommons(unittest.TestCase):
    def setUp(self):
        credit = {'source': 'https://commons.wikimedia.org/wiki/File:Synthetic.jpg',
                  'license': 'CC BY-SA 4.0', 'license_url': 'https://creativecommons.org/licenses/by-sa/4.0/'}
        self.photo = commons.Source('commons-300000001', 'https://upload.wikimedia.org/test.jpg',
                                    'a' * 40, 'b' * 64, 512, 400000002, 'image/jpeg', credit)

    def test_api_requests_only_current_image_and_notices(self):
        api = commons.api_request(self.photo)
        notices = commons.api_request(self.photo, notices=True)
        self.assertEqual(urlsplit(api.full_url).netloc, 'commons.wikimedia.org')
        self.assertEqual(urlsplit(api.full_url).path, '/w/api.php')
        query = parse_qs(urlsplit(api.full_url).query)
        self.assertEqual(query['action'], ['query'])
        self.assertEqual(query['iilimit'], ['1'])
        self.assertIn('timestamp', query['iiprop'][0].split('|'))
        self.assertEqual(parse_qs(urlsplit(notices.full_url).query), {
            'action': ['parse'], 'format': ['json'], 'formatversion': ['2'], 'pageid': ['300000001'],
            'prop': ['revid|categories|templates|parsewarnings'], 'maxlag': ['5']})

    def test_changed_deleted_or_unverifiable_live_page(self):
        def page(payload): return payload['query']['pages'][0]
        mutations = [
            lambda p: page(p).update(missing=True), lambda p: page(p).update(redirect=True),
            lambda p: page(p).update(pageid=300000002), lambda p: page(p).update(ns=0),
            lambda p: page(p).update(title='File:Something Else.jpg'), lambda p: page(p).update(lastrevid=400000003),
            lambda p: p.update(warnings={'query': 'unexpected warning'}), lambda p: p.update({'continue': {'clcontinue': 'abc'}}),
            lambda p: page(p)['imageinfo'][0]['extmetadata'].update(Restrictions={'value':'additional restrictions'}),
            lambda p: page(p)['imageinfo'][0].update(sha1='0'*40),
            lambda p: page(p)['imageinfo'][0].pop('timestamp'),
            lambda p: page(p)['imageinfo'][0].update(url=self.photo.url+'?unknown=1'),
            lambda p: page(p)['imageinfo'][0].update(size=self.photo.bytes+1),
            lambda p: page(p)['imageinfo'][0]['extmetadata'].update(LicenseUrl={'value':'https://creativecommons.org/licenses/by/4.0/'}),
        ]
        for n, mutate in enumerate(mutations):
            with self.subTest(case=n):
                payload = api_body(self.photo)
                mutate(payload)
                with self.assertRaises(base.SourceFailure):
                    commons.current_version(payload, self.photo)

    def test_official_localized_license_keeps_exact_kind_version_and_jurisdiction(self):
        cases = (
            ('CC0', 'https://creativecommons.org/publicdomain/zero/1.0/', 'http://creativecommons.org/publicdomain/zero/1.0/deed.en'),
            ('CC BY-SA 3.0 de', 'https://creativecommons.org/licenses/by-sa/3.0/de/',
             'https://creativecommons.org/licenses/by-sa/3.0/de/deed.en'),
        )
        for label, frozen_url, observed_url in cases:
            with self.subTest(label=label):
                photo = replace(self.photo, credit=dict(self.photo.credit, license=label, license_url=frozen_url))
                payload = api_body(photo)
                if label.endswith(' de'):
                    image_history(payload)
                current_metadata = payload['query']['pages'][0]['imageinfo'][0]['extmetadata']
                current_metadata['LicenseUrl']['value'] = observed_url
                self.assertEqual(commons.current_version(payload, photo), photo.lastrevid)

        label = 'CC BY-SA 3.0 de'
        canonical = 'https://creativecommons.org/licenses/by-sa/3.0/de/'
        with self.subTest(locale_variant='underscore_with_region'):
            self.assertEqual(commons.cc_license(label, canonical + 'deed.pt_BR'), '/licenses/by-sa/3.0/de')
        invalid = (
            'https://creativecommons.org/licenses/by-sa/3.0/deed.en',
            'https://creativecommons.org/licenses/by-sa/4.0/de/deed.en',
            'https://creativecommons.org/licenses/by/3.0/de/deed.en',
            'https://creativecommons.org/licenses/by-sa/3.0/fr/deed.en',
            'https://creativecommons.org.evil.example/licenses/by-sa/3.0/de/deed.en',
            'https://creativecommons.org@evil.example/licenses/by-sa/3.0/de/deed.en',
            'https://creativecommons.org:443/licenses/by-sa/3.0/de/deed.en',
            *(canonical + suffix for suffix in ('deed.en?alias=by', 'deed.en?', 'deed.en#de', 'deed.en#',
                                               '%64eed.en', 'deed.en%23bad', '../de/deed.en', '/deed.en',
                                               'deed.en/../foo', 'deed.en/path', 'deed.en/','deed.en.html',
                                               'deed', 'deed.', 'deed.1', 'deed.xxxxxxxxx', 'legalcode.en')),
        )
        for url in invalid:
            with self.subTest(link=url), self.assertRaises(ValueError):
                commons.cc_license(label, url)

    def test_only_exact_older_imageinfo_continuation_can_pass(self):
        def page(payload): return payload['query']['pages'][0]
        def image(payload): return page(payload)['imageinfo'][0]
        mutations = (
            lambda p: p.update({'batchcomplete': True}),
            lambda p: p.update({'continue': []}),
            lambda p: p['continue'].pop('continue'),
            lambda p: p['continue'].update(continue_key='||info'),
            lambda p: p['continue'].update({'continue': '||'}),
            lambda p: p['continue'].update(clcontinue='other module'),
            lambda p: p.update({'query-continue': {'imageinfo': {'iistart': 'legacy'}}}),
            lambda p: p['continue'].update(iistart='2013-09-31T13:19:44Z'),
            lambda p: p['continue'].update(iistart='2013-09-16T13:19:44+00:00'),
            lambda p: p['continue'].update(iistart='2013-09-16T13:21:46Z'),
            lambda p: p['continue'].update(iistart='2013-09-16T13:21:47Z'),
            lambda p: p['continue'].update(iistart=1234),
            lambda p: p.pop('query'),
            lambda p: page(p).pop('imageinfo'),
            lambda p: image(p).pop('timestamp'),
            lambda p: image(p).update(timestamp='not UTC'),
            lambda p: page(p)['imageinfo'].append(dict(image(p))),
            lambda p: page(p).update(lastrevid=400000003),
            lambda p: image(p).update(sha1='0'*40),
            lambda p: image(p).update(url=self.photo.url+'?unknown=true'),
        )
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                payload = image_history(api_body(self.photo))
                mutate(payload)
                with self.assertRaises(base.SourceFailure):
                    commons.current_version(payload, self.photo)

    def test_strict_notice_arrays_and_fresh_dispute_markers_block_original_request(self):
        mutations = [
            lambda p: p['parse'].pop('categories'), lambda p: p['parse'].pop('templates'),
            lambda p: p['parse'].update(categories=None), lambda p: p['parse'].update(templates={}),
            lambda p: p['parse'].update(categories=[{}]), lambda p: p['parse'].update(templates=[{'title': True}]),
            lambda p: p['parse'].update(pageid=300000002), lambda p: p['parse'].update(revid=400000003),
            lambda p: p['parse'].update(title='File:Something Else.jpg'),
            lambda p: p['parse'].update(parsewarnings=['warning']),
            lambda p: p['parse'].pop('parsewarnings'),
            lambda p: p.update(warnings={'parse': 'warning'}),
            lambda p: p.update({'continue': {'token': 'abc'}}),
            lambda p: p.update({'continue': {'iistart': '2013-09-16T13:19:44Z', 'continue': '||info'}}),
        ]
        for title in ('Template:No permission since', 'Template:Disputed copyright status',
                      'Template:Copyright claims disputed', 'Template:Delete2', 'Template:SpeedyDelete',
                      'Template:Deletion nomination', 'Template:Copyvionote'):
            mutations.append(lambda p, title=title: p['parse']['templates'].append({'title': title}))
        for label in ('Files with no machine-readable license', 'Personality rights warning',
                      'Copyright status disputed', 'Files nominated for deletion'):
            mutations.append(lambda p, label=label: p['parse']['categories'].append({'category': label}))
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                payload = notices_body(self.photo)
                mutate(payload)
                with self.assertRaises(base.SourceFailure):
                    commons.check_notices(payload, self.photo, self.photo.lastrevid)

    def test_explicitly_empty_notice_lists_are_valid(self):
        payload = notices_body(self.photo)
        payload['parse'].update(categories=[], templates=[])
        commons.check_notices(payload, self.photo, self.photo.lastrevid)

    def test_frozen_public_domain_requires_current_explicit_affirmation(self):
        public = replace(self.photo, credit=dict(self.photo.credit, license='Public domain', license_url=self.photo.credit['source']))
        payload = api_body(public)
        ext = payload['query']['pages'][0]['imageinfo'][0]['extmetadata']
        ext['LicenseUrl'] = {'value': ''}
        with self.assertRaisesRegex(base.SourceFailure, 'public-domain status'):
            commons.current_version(payload, public)
        ext['Copyrighted'] = {'value': 'False'}
        self.assertEqual(commons.current_version(payload, public), 400000002)


if __name__ == '__main__':
    unittest.main()
