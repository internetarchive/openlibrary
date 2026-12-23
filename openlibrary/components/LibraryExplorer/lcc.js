import { _ } from '../../plugins/openlibrary/js/i18n.js';

/**
 * The Library of Congress Classification tree, as `/explore` shows it. The translated names are in that page's own catalog
 * (`PAGE_CATALOG_SOURCES` in openlibrary/i18n/__init__.py), so another page that imports this shows English.
 *
 * @type {import('./utils.js').ClassificationNode[]}
 */
export default [
    {
        name: _('General Works'),
        short: 'A',
        query: 'A*',
        children: [
            {
                name: _('Collections. Series. Collected works'),
                short: 'AC',
                query: 'AC*',
                count: 21960
            },
            {
                name: _('Encyclopedias'),
                short: 'AE',
                query: 'AE*',
                count: 2260
            },
            {
                name: _('Dictionaries and other general reference works'),
                short: 'AG',
                query: 'AG*',
                count: 3721
            },
            {
                name: _('Indexes'),
                short: 'AI',
                query: 'AI*',
                count: 332
            },
            {
                name: _('Museums. Collectors and collecting'),
                short: 'AM',
                query: 'AM*',
                count: 4862
            },
            {
                name: _('Newspapers'),
                short: 'AN',
                query: 'AN*',
                count: 25
            },
            {
                name: _('Periodicals'),
                short: 'AP',
                query: 'AP*',
                count: 4180
            },
            {
                name: _('Academies and learned societies'),
                short: 'AS',
                query: 'AS*',
                count: 17666
            },
            {
                name: _('Yearbooks. Almanacs. Directories'),
                short: 'AY',
                query: 'AY*',
                count: 646
            },
            {
                name: _('History of scholarship and learning. The humanities'),
                short: 'AZ',
                query: 'AZ*',
                count: 1660
            }
        ],
        count: 57390
    },
    {
        name: _('Philosophy. Psychology. Religion'),
        short: 'B',
        query: 'B*',
        children: [
            {
                name: _('Philosophy (General)'),
                short: 'B',
                query: 'B--*',
                count: 88382
            },
            {
                name: _('Logic'),
                short: 'BC',
                query: 'BC*',
                count: 4484
            },
            {
                name: _('Speculative philosophy'),
                short: 'BD',
                query: 'BD*',
                count: 17392
            },
            {
                name: _('Psychology'),
                short: 'BF',
                query: 'BF*',
                count: 81830
            },
            {
                name: _('Aesthetics'),
                short: 'BH',
                query: 'BH*',
                count: 5223
            },
            {
                name: _('Ethics'),
                short: 'BJ',
                query: 'BJ*',
                count: 23833
            },
            {
                name: _('Religions. Mythology. Rationalism'),
                short: 'BL',
                query: 'BL*',
                count: 68643
            },
            {
                name: _('Judaism'),
                short: 'BM',
                query: 'BM*',
                count: 48730
            },
            {
                name: _('Islam. Bahaism. Theosophy, etc.'),
                short: 'BP',
                query: 'BP*',
                count: 51753
            },
            {
                name: _('Buddhism'),
                short: 'BQ',
                query: 'BQ*',
                count: 24951
            },
            {
                name: _('Christianity'),
                short: 'BR',
                query: 'BR*',
                count: 44414
            },
            {
                name: _('The Bible'),
                short: 'BS',
                query: 'BS*',
                count: 65522
            },
            {
                name: _('Doctrinal theology'),
                short: 'BT',
                query: 'BT*',
                count: 43865
            },
            {
                name: _('Practical Theology'),
                short: 'BV',
                query: 'BV*',
                count: 75533
            },
            {
                name: _('Christian Denominations'),
                short: 'BX',
                query: 'BX*',
                count: 139720
            }
        ],
        count: 779214
    },
    {
        name: _('Auxiliary Sciences of History'),
        short: 'C',
        query: 'C*',
        children: [
            {
                name: _('Auxiliary Sciences of History'),
                short: 'C',
                query: 'C--*',
                count: 114
            },
            {
                name: _('History of Civilization'),
                short: 'CB',
                query: 'CB*',
                count: 11227
            },
            {
                name: _('Archaeology'),
                short: 'CC',
                query: 'CC*',
                count: 4745
            },
            {
                name: _('Diplomatics. Archives. Seals'),
                short: 'CD',
                query: 'CD*',
                count: 11162
            },
            {
                name: _('Technical Chronology. Calendar'),
                short: 'CE',
                query: 'CE*',
                count: 1163
            },
            {
                name: _('Numismatics'),
                short: 'CJ',
                query: 'CJ*',
                count: 7459
            },
            {
                name: _('Inscriptions. Epigraphy'),
                short: 'CN',
                query: 'CN*',
                count: 2043
            },
            {
                name: _('Heraldry'),
                short: 'CR',
                query: 'CR*',
                count: 5230
            },
            {
                name: _('Genealogy'),
                short: 'CS',
                query: 'CS*',
                count: 56240
            },
            {
                name: _('Biography'),
                short: 'CT',
                query: 'CT*',
                count: 27161
            }
        ],
        count: 165974
    },
    {
        name: _('World History and History of Europe, Asia, Africa, Australia, New Zealand, etc.'),
        short: 'D',
        query: 'D*',
        children: [
            {
                name: _('History (General)'),
                short: 'D',
                query: 'D--*',
                count: 120740
            },
            {
                name: _('Great Britain'),
                short: 'DA',
                query: 'DA*',
                count: 66849
            },
            {
                name: _('Central Europe'),
                short: 'DAW',
                query: 'DAW*',
                count: 287
            },
            {
                name: _('Austria – Liechtenstein – Hungary – Czechoslovakia'),
                short: 'DB',
                query: 'DB*',
                count: 26333
            },
            {
                name: _('France – Andorra – Monaco'),
                short: 'DC',
                query: 'DC*',
                count: 52275
            },
            {
                name: _('Germany'),
                short: 'DD',
                query: 'DD*',
                count: 49421
            },
            {
                name: _('Greco-Roman World'),
                short: 'DE',
                query: 'DE*',
                count: 1969
            },
            {
                name: _('Greece'),
                short: 'DF',
                query: 'DF*',
                count: 12548
            },
            {
                name: _('Italy – Malta'),
                short: 'DG',
                query: 'DG*',
                count: 43272
            },
            {
                name: _('Low Countries – Benelux Countries'),
                short: 'DH',
                query: 'DH*',
                count: 4933
            },
            {
                name: _('Netherlands (Holland)'),
                short: 'DJ',
                query: 'DJ*',
                count: 7544
            },
            {
                name: _('Eastern Europe (General)'),
                short: 'DJK',
                query: 'DJK*',
                count: 2506
            },
            {
                name: _('Russia. Soviet Union. Former Soviet Republics – Poland'),
                short: 'DK',
                query: 'DK*',
                count: 91135
            },
            {
                name: _('Northern Europe. Scandinavia'),
                short: 'DL',
                query: 'DL*',
                count: 15540
            },
            {
                name: _('Spain – Portugal'),
                short: 'DP',
                query: 'DP*',
                count: 37978
            },
            {
                name: _('Switzerland'),
                short: 'DQ',
                query: 'DQ*',
                count: 5944
            },
            {
                name: _('Balkan Peninsula'),
                short: 'DR',
                query: 'DR*',
                count: 40157
            },
            {
                name: _('Asia'),
                short: 'DS',
                query: 'DS*',
                count: 273326
            },
            {
                name: _('Africa'),
                short: 'DT',
                query: 'DT*',
                count: 61190
            },
            {
                name: _('Oceania (South Seas)'),
                short: 'DU',
                query: 'DU*',
                count: 15877
            },
            {
                name: _('Romanies'),
                short: 'DX',
                query: 'DX*',
                count: 1117
            }
        ],
        count: 925581
    },
    {
        name: _('History of America'),
        short: 'E',
        query: 'E*',
        children: [
            {
                name: _('E does not have any subclasses'),
                short: 'E',
                query: 'E--*',
                count: 138490
            }
        ],
        count: 138786
    },
    {
        name: _('Local History of the Americas'),
        short: 'F',
        query: 'F*',
        children: [
            {
                name: _('F does not have any official subclasses'),
                short: 'F',
                query: 'F--*',
                count: 260680
            },
            {
                name: _('Canadian History (Unofficial)'),
                short: 'FC',
                query: 'FC*',
                count: 2980
            }
        ],
        count: 264350
    },
    {
        name: _('Geography, Anthropology, Recreation'),
        short: 'G',
        query: 'G*',
        children: [
            {
                name: _('Geography (General). Atlases. Maps'),
                short: 'G',
                query: 'G--*',
                count: 35451
            },
            {
                name: _('Mathematical geography. Cartography'),
                short: 'GA',
                query: 'GA*',
                count: 4406
            },
            {
                name: _('Physical geography'),
                short: 'GB',
                query: 'GB*',
                count: 21008
            },
            {
                name: _('Oceanography'),
                short: 'GC',
                query: 'GC*',
                count: 7433
            },
            {
                name: _('Environmental Sciences'),
                short: 'GE',
                query: 'GE*',
                count: 6211
            },
            {
                name: _('Human ecology. Anthropogeography'),
                short: 'GF',
                query: 'GF*',
                count: 5234
            },
            {
                name: _('Anthropology'),
                short: 'GN',
                query: 'GN*',
                count: 34826
            },
            {
                name: _('Folklore'),
                short: 'GR',
                query: 'GR*',
                count: 22085
            },
            {
                name: _('Manners and customs (General)'),
                short: 'GT',
                query: 'GT*',
                count: 17784
            },
            {
                name: _('Recreation. Leisure'),
                short: 'GV',
                query: 'GV*',
                count: 99104
            }
        ],
        count: 252976
    },
    {
        name: _('Social Sciences'),
        short: 'H',
        query: 'H*',
        children: [
            {
                name: _('Social sciences (General)'),
                short: 'H',
                query: 'H--*',
                count: 12346
            },
            {
                name: _('Statistics'),
                short: 'HA',
                query: 'HA*',
                count: 14651
            },
            {
                name: _('Economic theory. Demography'),
                short: 'HB',
                query: 'HB*',
                count: 62244
            },
            {
                name: _('Economic history and conditions'),
                short: 'HC',
                query: 'HC*',
                count: 150607
            },
            {
                name: _('Industries. Land use. Labor'),
                short: 'HD',
                query: 'HD*',
                count: 311800
            },
            {
                name: _('Transportation and communications'),
                short: 'HE',
                query: 'HE*',
                count: 49179
            },
            {
                name: _('Commerce'),
                short: 'HF',
                query: 'HF*',
                count: 109831
            },
            {
                name: _('Finance'),
                short: 'HG',
                query: 'HG*',
                count: 79832
            },
            {
                name: _('Public finance'),
                short: 'HJ',
                query: 'HJ*',
                count: 29813
            },
            {
                name: _('Sociology (General)'),
                short: 'HM',
                query: 'HM*',
                count: 34366
            },
            {
                name: _('Social history and conditions. Social problems. Social reform'),
                short: 'HN',
                query: 'HN*',
                count: 51201
            },
            {
                name: _('The family. Marriage, Women and Sexuality'),
                short: 'HQ',
                query: 'HQ*',
                count: 102076
            },
            {
                name: _('Societies: secret, benevolent, etc.'),
                short: 'HS',
                query: 'HS*',
                count: 6531
            },
            {
                name: _('Communities. Classes. Races'),
                short: 'HT',
                query: 'HT*',
                count: 38993
            },
            {
                name: _('Social pathology. Social and public welfare. Criminology'),
                short: 'HV',
                query: 'HV*',
                count: 126438
            },
            {
                name: _('Socialism. Communism. Anarchism'),
                short: 'HX',
                query: 'HX*',
                count: 35010
            }
        ],
        count: 1204241
    },
    {
        name: _('Political Science'),
        short: 'J',
        query: 'J*',
        children: [
            {
                name: _('General legislative and executive papers'),
                short: 'J',
                query: 'J--*',
                count: 6260
            },
            {
                name: _('Political science (General)'),
                short: 'JA',
                query: 'JA*',
                count: 10626
            },
            {
                name: _('Political theory'),
                short: 'JC',
                query: 'JC*',
                count: 29771
            },
            {
                name: _('Political institutions and public administration'),
                short: 'JF',
                query: 'JF*',
                count: 9046
            },
            {
                name: _('Political institutions and public administration (North America)'),
                short: 'JJ',
                query: 'JJ*',
                count: 13
            },
            {
                name: _('Political institutions and public administration (United States)'),
                short: 'JK',
                query: 'JK*',
                count: 24459
            },
            {
                name: _('Political institutions and public administration (Canada, Latin America, etc.)'),
                short: 'JL',
                query: 'JL*',
                count: 13814
            },
            {
                name: _('Political institutions and public administration (Europe)'),
                short: 'JN',
                query: 'JN*',
                count: 42253
            },
            {
                name: _('Political institutions and public administration (Asia, Africa, Australia, Pacific Area, etc.)'),
                short: 'JQ',
                query: 'JQ*',
                count: 27999
            },
            {
                name: _('Local government. Municipal government'),
                short: 'JS',
                query: 'JS*',
                count: 16161
            },
            {
                name: _('Colonies and colonization. Emigration and immigration. International migration'),
                short: 'JV',
                query: 'JV*',
                count: 9720
            },
            {
                name: _('International law, see JZ and KZ (obsolete)'),
                short: 'JX',
                query: 'JX*',
                count: 32673
            },
            {
                name: _('International relations'),
                short: 'JZ',
                query: 'JZ*',
                count: 8440
            }
        ],
        count: 230377
    },
    {
        name: _('Law'),
        short: 'K',
        query: 'K*',
        children: [
            {
                name: _('Law in general. Comparative and uniform law. Jurisprudence'),
                short: 'K',
                query: 'K--*',
                count: 37742
            },
            {
                name: _('Religious law in general. Comparative religious law. Jurisprudence'),
                short: 'KB',
                query: 'KB*',
                count: 4441
            },
            {
                name: _('Jewish law'),
                short: 'KBM',
                query: 'KBM*',
                count: 565
            },
            {
                name: _('Islamic law'),
                short: 'KBP',
                query: 'KBP*',
                count: 2357
            },
            {
                name: _('History of canon law'),
                short: 'KBR',
                query: 'KBR*',
                count: 770
            },
            {
                name: _('Canon law of Eastern churches'),
                short: 'KBS',
                query: 'KBS*',
                count: 13
            },
            {
                name: _('Canon law of Eastern Rite Churches in Communion with the Holy See of Rome'),
                short: 'KBT',
                query: 'KBT*',
                count: 8
            },
            {
                name: _('Law of the Roman Catholic Church. The Holy See'),
                short: 'KBU',
                query: 'KBU*',
                count: 500
            },
            {
                name: _('KD/KDK - United Kingdom and Ireland'),
                short: 'KD/KDK',
                query: '[KD TO KDK]',
                count: 14892
            },
            {
                name: _('America. North America'),
                short: 'KDZ',
                query: 'KDZ*',
                count: 533
            },
            {
                name: _('Canada'),
                short: 'KE',
                query: 'KE*',
                count: 6838
            },
            {
                name: _('United States'),
                short: 'KF',
                query: 'KF*',
                count: 159421
            },
            {
                name: _('Latin America – Mexico and Central America – West Indies. Caribbean area'),
                short: 'KG',
                query: 'KG*',
                count: 9997
            },
            {
                name: _('South America'),
                short: 'KH',
                query: 'KH*',
                count: 25843
            },
            {
                name: _('KJ-KKZ – Europe'),
                short: 'KJ-KKZ',
                query: '[KJ TO KKZ]',
                count: 86686
            },
            {
                name: _('KL-KWX – Asia and Eurasia, Africa, Pacific Area, and Antarctica'),
                short: 'KL-KWX',
                query: '[KL TO KWX]',
                count: 53117
            },
            {
                name: _('KU/KUQ – Law of Australia and New Zealand'),
                short: 'KU/KUQ',
                query: '[KU TO KUQ]',
                count: 1879
            },
            {
                name: _('Law of nations'),
                short: 'KZ',
                query: 'KZ*',
                count: 4700
            }
        ],
        count: 405638
    },
    {
        name: _('Education'),
        short: 'L',
        query: 'L*',
        children: [
            {
                name: _('Education (General)'),
                short: 'L',
                query: 'L--*',
                count: 5814
            },
            {
                name: _('History of education'),
                short: 'LA',
                query: 'LA*',
                count: 151676
            },
            {
                name: _('Theory and practice of education'),
                short: 'LB',
                query: 'LB*',
                count: 101949
            },
            {
                name: _('Special aspects of education'),
                short: 'LC',
                query: 'LC*',
                count: 49480
            },
            {
                name: _('Individual institutions – United States'),
                short: 'LD',
                query: 'LD*',
                count: 7100
            },
            {
                name: _('Individual institutions – America (except United States)'),
                short: 'LE',
                query: 'LE*',
                count: 4789
            },
            {
                name: _('Individual institutions – Europe'),
                short: 'LF',
                query: 'LF*',
                count: 6758
            },
            {
                name: _('Individual institutions – Asia, Africa, Indian Ocean islands, Australia, New Zealand, Pacific islands'),
                short: 'LG',
                query: 'LG*',
                count: 2860
            },
            {
                name: _('College and school magazines and papers'),
                short: 'LH',
                query: 'LH*',
                count: 86
            },
            {
                name: _('Student fraternities and societies, United States'),
                short: 'LJ',
                query: 'LJ*',
                count: 405
            },
            {
                name: _('Textbooks'),
                short: 'LT',
                query: 'LT*',
                count: 185
            }
        ],
        count: 329854
    },
    {
        name: _('Music'),
        short: 'M',
        query: 'M*',
        children: [
            {
                name: _('Music'),
                short: 'M',
                query: 'M--*',
                count: 39644
            },
            {
                name: _('Literature on music'),
                short: 'ML',
                query: 'ML*',
                count: 121513
            },
            {
                name: _('Instruction and study'),
                short: 'MT',
                query: 'MT*',
                count: 17726
            }
        ],
        count: 178906
    },
    {
        name: _('Fine Arts'),
        short: 'N',
        query: 'N*',
        children: [
            {
                name: _('Visual arts'),
                short: 'N',
                query: 'N--*',
                count: 108512
            },
            {
                name: _('Architecture'),
                short: 'NA',
                query: 'NA*',
                count: 73600
            },
            {
                name: _('Sculpture'),
                short: 'NB',
                query: 'NB*',
                count: 20228
            },
            {
                name: _('Drawing. Design. Illustration'),
                short: 'NC',
                query: 'NC*',
                count: 26757
            },
            {
                name: _('Painting'),
                short: 'ND',
                query: 'ND*',
                count: 78825
            },
            {
                name: _('Print media'),
                short: 'NE',
                query: 'NE*',
                count: 13792
            },
            {
                name: _('Decorative arts'),
                short: 'NK',
                query: 'NK*',
                count: 50545
            },
            {
                name: _('Arts in general'),
                short: 'NX',
                query: 'NX*',
                count: 13103
            }
        ],
        count: 380372
    },
    {
        name: _('Language and Literature'),
        short: 'P',
        query: 'P*',
        count: 2180107,
        children: [
            {
                name: _('Philology. Linguistics'),
                short: 'P',
                query: 'P--*',
                count: 50100
            },
            {
                name: _('Greek language and literature. Latin language and literature'),
                short: 'PA',
                query: 'PA*',
                count: 43509
            },
            {
                name: _('Modern languages. Celtic languages and literature'),
                short: 'PB',
                query: 'PB*',
                count: 7256
            },
            {
                name: _('Romanic languages'),
                short: 'PC',
                query: 'PC*',
                count: 52499
            },
            {
                name: _('Germanic languages. Scandinavian languages'),
                short: 'PD',
                query: 'PD*',
                count: 4446
            },
            {
                name: _('English language'),
                short: 'PE',
                query: 'PE*',
                count: 37083
            },
            {
                name: _('West Germanic languages'),
                short: 'PF',
                query: 'PF*',
                count: 12245
            },
            {
                name: _('Slavic languages and literatures. Baltic languages. Albanian language'),
                short: 'PG',
                query: 'PG*',
                count: 168251
            },
            {
                name: _('Uralic languages. Basque language'),
                short: 'PH',
                query: 'PH*',
                count: 20681
            },
            {
                name: _('Oriental languages and literatures'),
                short: 'PJ',
                query: 'PJ*',
                count: 63584
            },
            {
                name: _('Indo-Iranian languages and literatures'),
                short: 'PK',
                query: 'PK*',
                count: 130947
            },
            {
                name: _('Languages and literatures of Eastern Asia, Africa, Oceania'),
                short: 'PL',
                query: 'PL*',
                count: 186764
            },
            {
                name: _('Hyperborean, Native American, and artificial languages'),
                short: 'PM',
                query: 'PM*',
                count: 6445
            },
            {
                name: _('Literature (General)'),
                short: 'PN',
                query: 'PN*',
                count: 223075
            },
            {
                name: _('French literature – Italian literature – Spanish literature – Portuguese literature'),
                short: 'PQ',
                query: 'PQ*',
                count: 338153
            },
            {
                name: _('English literature'),
                short: 'PR',
                query: 'PR*',
                count: 216081
            },
            {
                name: _('American literature'),
                short: 'PS',
                query: 'PS*',
                count: 289364
            },
            {
                name: _(
                    'German literature – Dutch literature – Flemish literature since 1830 – Afrikaans literature -Scandinavian literature – Old Norse literature: Old Icelandic and Old Norwegian – Modern Icelandic literature – Faroese literature – Danish literature – Norwegian literature – Swedish literature'
                ),
                short: 'PT',
                query: 'PT*',
                count: 129018
            },
            {
                name: _('Fiction and juvenile belles lettres'),
                short: 'PZ',
                query: 'PZ*',
                count: 286328
            }
        ]
    },
    {
        name: _('Science'),
        short: 'Q',
        query: 'Q*',
        children: [
            {
                name: _('Science (General)'),
                short: 'Q',
                query: 'Q--*',
                count: 46944
            },
            {
                name: _('Mathematics'),
                short: 'QA',
                query: 'QA*',
                count: 129662
            },
            {
                name: _('Astronomy'),
                short: 'QB',
                query: 'QB*',
                count: 23893
            },
            {
                name: _('Physics'),
                short: 'QC',
                query: 'QC*',
                count: 71446
            },
            {
                name: _('Chemistry'),
                short: 'QD',
                query: 'QD*',
                count: 36150
            },
            {
                name: _('Geology'),
                short: 'QE',
                query: 'QE*',
                count: 65227
            },
            {
                name: _('Natural history – Biology'),
                short: 'QH',
                query: 'QH*',
                count: 52515
            },
            {
                name: _('Botany'),
                short: 'QK',
                query: 'QK*',
                count: 32111
            },
            {
                name: _('Zoology'),
                short: 'QL',
                query: 'QL*',
                count: 70708
            },
            {
                name: _('Human anatomy'),
                short: 'QM',
                query: 'QM*',
                count: 4751
            },
            {
                name: _('Physiology'),
                short: 'QP',
                query: 'QP*',
                count: 34663
            },
            {
                name: _('Microbiology'),
                short: 'QR',
                query: 'QR*',
                count: 9638
            }
        ],
        count: 568294
    },
    {
        name: _('Medicine'),
        short: 'R',
        query: 'R*',
        children: [
            {
                name: _('Medicine (General)'),
                short: 'R',
                query: 'R--*',
                count: 33272
            },
            {
                name: _('Public aspects of medicine'),
                short: 'RA',
                query: 'RA*',
                count: 61473
            },
            {
                name: _('Pathology'),
                short: 'RB',
                query: 'RB*',
                count: 6867
            },
            {
                name: _('Internal medicine'),
                short: 'RC',
                query: 'RC*',
                count: 100729
            },
            {
                name: _('Surgery'),
                short: 'RD',
                query: 'RD*',
                count: 17509
            },
            {
                name: _('Ophthalmology'),
                short: 'RE',
                query: 'RE*',
                count: 4763
            },
            {
                name: _('Otorhinolaryngology'),
                short: 'RF',
                query: 'RF*',
                count: 2599
            },
            {
                name: _('Gynecology and Obstetrics'),
                short: 'RG',
                query: 'RG*',
                count: 12204
            },
            {
                name: _('Pediatrics'),
                short: 'RJ',
                query: 'RJ*',
                count: 18034
            },
            {
                name: _('Dentistry'),
                short: 'RK',
                query: 'RK*',
                count: 5000
            },
            {
                name: _('Dermatology'),
                short: 'RL',
                query: 'RL*',
                count: 2265
            },
            {
                name: _('Therapeutics. Pharmacology'),
                short: 'RM',
                query: 'RM*',
                count: 19465
            },
            {
                name: _('Pharmacy and materia medica'),
                short: 'RS',
                query: 'RS*',
                count: 7039
            },
            {
                name: _('Nursing'),
                short: 'RT',
                query: 'RT*',
                count: 9012
            },
            {
                name: _('Botanic, Thomsonian, and Eclectic medicine'),
                short: 'RV',
                query: 'RV*',
                count: 101
            },
            {
                name: _('Homeopathy'),
                short: 'RX',
                query: 'RX*',
                count: 843
            },
            {
                name: _('Other systems of medicine'),
                short: 'RZ',
                query: 'RZ*',
                count: 2245
            }
        ],
        count: 301951
    },
    {
        name: _('Agriculture'),
        short: 'S',
        query: 'S*',
        children: [
            {
                name: _('Agriculture (General)'),
                short: 'S',
                query: 'S--*',
                count: 35260
            },
            {
                name: _('Horticulture. Plant propagation. Plant breeding'),
                short: 'SB',
                query: 'SB*',
                count: 41678
            },
            {
                name: _('Forestry. Arboriculture. Silviculture'),
                short: 'SD',
                query: 'SD*',
                count: 15361
            },
            {
                name: _('Animal husbandry. Animal science'),
                short: 'SF',
                query: 'SF*',
                count: 31911
            },
            {
                name: _('Aquaculture. Fisheries. Angling'),
                short: 'SH',
                query: 'SH*',
                count: 15066
            },
            {
                name: _('Hunting'),
                short: 'SK',
                query: 'SK*',
                count: 6909
            }
        ],
        count: 145367
    },
    {
        name: _('Technology'),
        short: 'T',
        query: 'T*',
        children: [
            {
                name: _('Technology (General)'),
                short: 'T',
                query: 'T--*',
                count: 30761
            },
            {
                name: _('Engineering Civil engineering (General).'),
                short: 'TA',
                query: 'TA*',
                count: 50901
            },
            {
                name: _('Hydraulic engineering. Ocean engineering'),
                short: 'TC',
                query: 'TC*',
                count: 11968
            },
            {
                name: _('Environmental technology. Sanitary engineering'),
                short: 'TD',
                query: 'TD*',
                count: 38265
            },
            {
                name: _('Highway engineering. Roads and pavements'),
                short: 'TE',
                query: 'TE*',
                count: 6151
            },
            {
                name: _('Railroad engineering and operation'),
                short: 'TF',
                query: 'TF*',
                count: 8643
            },
            {
                name: _('Bridges'),
                short: 'TG',
                query: 'TG*',
                count: 3036
            },
            {
                name: _('Building construction'),
                short: 'TH',
                query: 'TH*',
                count: 20578
            },
            {
                name: _('Mechanical engineering and machinery'),
                short: 'TJ',
                query: 'TJ*',
                count: 30395
            },
            {
                name: _('Electrical engineering. Electronics. Nuclear engineering'),
                short: 'TK',
                query: 'TK*',
                count: 62138
            },
            {
                name: _('Motor vehicles. Aeronautics. Astronautics'),
                short: 'TL',
                query: 'TL*',
                count: 44566
            },
            {
                name: _('Mining engineering. Metallurgy'),
                short: 'TN',
                query: 'TN*',
                count: 34961
            },
            {
                name: _('Chemical technology'),
                short: 'TP',
                query: 'TP*',
                count: 29893
            },
            {
                name: _('Photography'),
                short: 'TR',
                query: 'TR*',
                count: 26186
            },
            {
                name: _('Manufacturing engineering. Mass production'),
                short: 'TS',
                query: 'TS*',
                count: 28813
            },
            {
                name: _('Handicrafts. Arts and crafts'),
                short: 'TT',
                query: 'TT*',
                count: 28276
            },
            {
                name: _('Home economics'),
                short: 'TX',
                query: 'TX*',
                count: 64812
            }
        ],
        count: 516320
    },
    {
        name: _('Military Science'),
        short: 'U',
        query: 'U*',
        children: [
            {
                name: _('Military science (General)'),
                short: 'U',
                query: 'U--*',
                count: 15015
            },
            {
                name: _('Armies: Organization, distribution, military situation'),
                short: 'UA',
                query: 'UA*',
                count: 20466
            },
            {
                name: _('Military administration'),
                short: 'UB',
                query: 'UB*',
                count: 6879
            },
            {
                name: _('Military maintenance and transportation'),
                short: 'UC',
                query: 'UC*',
                count: 2535
            },
            {
                name: _('Infantry'),
                short: 'UD',
                query: 'UD*',
                count: 1056
            },
            {
                name: _('Cavalry. Armor'),
                short: 'UE',
                query: 'UE*',
                count: 324
            },
            {
                name: _('Artillery'),
                short: 'UF',
                query: 'UF*',
                count: 2107
            },
            {
                name: _('Military engineering. Air forces'),
                short: 'UG',
                query: 'UG*',
                count: 11271
            },
            {
                name: _('Other military services'),
                short: 'UH',
                query: 'UH*',
                count: 1303
            }
        ],
        count: 60711
    },
    {
        name: _('Naval Science'),
        short: 'V',
        query: 'V*',
        children: [
            {
                name: _('Naval science (General)'),
                short: 'V',
                query: 'V--*',
                count: 4018
            },
            {
                name: _('Navies: Organization, distribution, naval situation'),
                short: 'VA',
                query: 'VA*',
                count: 3131
            },
            {
                name: _('Naval administration'),
                short: 'VB',
                query: 'VB*',
                count: 459
            },
            {
                name: _('Naval maintenance'),
                short: 'VC',
                query: 'VC*',
                count: 248
            },
            {
                name: _('Naval seamen'),
                short: 'VD',
                query: 'VD*',
                count: 35
            },
            {
                name: _('Marines'),
                short: 'VE',
                query: 'VE*',
                count: 510
            },
            {
                name: _('Naval ordnance'),
                short: 'VF',
                query: 'VF*',
                count: 182
            },
            {
                name: _('Minor services of navies'),
                short: 'VG',
                query: 'VG*',
                count: 922
            },
            {
                name: _('Navigation. Merchant marine'),
                short: 'VK',
                query: 'VK*',
                count: 5832
            },
            {
                name: _('Naval architecture. Shipbuilding. Marine engineering'),
                short: 'VM',
                query: 'VM*',
                count: 7783
            }
        ],
        count: 23018
    },
    {
        name: _('Bibliography, Library Science'),
        short: 'Z',
        query: 'Z*',
        children: [
            {
                name: _('Books (General). Writing. Paleography. Book industries and trade. Libraries. Bibliography'),
                short: 'Z',
                query: 'Z--*',
                count: 176479
            },
            {
                name: _('Information resources/materials'),
                short: 'ZA',
                query: 'ZA*',
                count: 1146
            }
        ],
        count: 177625
    }
];
